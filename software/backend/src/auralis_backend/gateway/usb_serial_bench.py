"""USB serial bench transport: the wearable's link layer over its USB cable, for bench tests only.

What it carries: the BLE protocol's own messages, fragment by fragment, as the text lines of the firmware's USB bench
link (``firmware/esp32/auralis_model_d/serial_link_codec.h``): ``AURL I <hex>`` holds the DEVICE_INFO message (the BLE
INFO characteristic), ``AURL F <hex>`` one DATA fragment (one BLE notification). The bytes go unchanged to the same
gate as BLE notifications (``ble.gate.DeviceLink``): framing, reassembly, compatibility, admission, decoding, storage
and the API are those of the BLE path. Nothing here decodes a record.

Who may use it: only a gateway started with the explicit bench setting (``AURALIS_BACKEND_BENCH_USB_SERIAL``), and
only for a device running the diagnostic firmware: ``read_info`` refuses a DEVICE_INFO without the diagnostic-build
flag (``bench_firmware_required``). The firmware's USB bench link exists only in the diagnostic build, whose bench-only
configuration excites the electrodes for resistor fixtures and prints "NEVER connect a person". Physical BLE stays
refused (``PHYSICAL_COLLECTION_AUTHORISED``); this transport does not change that.

Device identification: a USB cable or an open port is never taken for a device. Discovery opens only Espressif USB
ports (vendor 0x303A; or the one port named by ``AURALIS_BACKEND_BENCH_USB_SERIAL_PORT``), asks ``AURL HELLO`` and
lists the port only if a valid DEVICE_INFO message (protocol CRC, type, major version) comes back. A port that cannot
be opened (another program holds it) is skipped and counted. Ports are named by the operating system (COM5,
/dev/ttyACM0); none is configured in code.

Lifecycle: ``connect`` opens the port and takes the link (``AURL OPEN``), ``start_notifications`` subscribes (the
firmware then starts its bench live run), ``disconnect`` releases it (``AURL CLOSE``). The transport sends
``AURL HELLO`` every ``KEEPALIVE_S`` (the firmware releases a silent host after 30 s) and reports a lost link
(``on_disconnect``) when the port fails (unplugged, the device reset), when the device stays silent for
``DEVICE_SILENCE_S``, or when the device's boot identifier changes (it restarted behind an open port). The gateway's
reconnection policy does the rest, exactly as for BLE.

``pyserial`` is an optional dependency (requirements/bench.txt), imported only when this transport is built.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import importlib
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from types import ModuleType
from typing import Any, Final

from auralis_ble import protocol as P

from ..ble.compatibility import GattProfile, TransportKind
from .transport import BleConnection, DiscoveredPeer, TransportError

_log = logging.getLogger("auralis_backend.gateway.usb_serial")

#: USB-IF vendor ID of Espressif Systems. The XIAO ESP32-C3 enumerates with its chip's built-in USB Serial/JTAG
#: controller (product 0x1001); other Espressif USB products are probed too and identified by their answer only.
ESPRESSIF_USB_VID: Final = 0x303A
#: The fragment size the firmware's bench link uses (BLP_ATT_MTU_LOCAL in ble_protocol.h).
LINK_MTU: Final = 247
BAUD: Final = 115200  # ignored by USB CDC, stated for USB-UART bridges
PEER_SERIAL: Final = "usb-sn:"  # a port found by its USB serial number (stable across re-plugging)
PEER_PORT: Final = "usb-port:"  # a port found by its name (the configured port, or one without a serial number)
PROBE_TIMEOUT_S: Final = 2.0
ACK_TIMEOUT_S: Final = 3.0
KEEPALIVE_S: Final = 10.0
DEVICE_SILENCE_S: Final = 25.0
READ_TIMEOUT_S: Final = 0.2
MAX_LINE: Final = 1200  # "AURL F " + 2 x 517 hex digits + newline, with margin

GUIDANCE: Final = (
    "BENCH ONLY: the wearable runs the diagnostic bench firmware on its USB cable. Connect test fixtures (a resistor "
    "on the electrode terminals, a reflective target over the pulse sensor), never a person.",
    "Close any serial monitor first: the gateway needs the wearable's serial port to itself.",
    "A listed device has answered with its identity on the USB bench link; it is not registered or checked yet.",
)


def _load_pyserial() -> tuple[ModuleType, ModuleType]:
    try:
        serial = importlib.import_module("serial")
        list_ports = importlib.import_module("serial.tools.list_ports")
    except ImportError as e:
        raise TransportError("serial_library_unavailable", "pyserial is not installed (requirements/bench.txt)") from e
    return serial, list_ports


def parse_info(line: str) -> bytes | None:
    """The DEVICE_INFO message of an ``AURL I <hex>`` line, or None when the line is not a valid one."""
    if not line.startswith("AURL I "):
        return None
    try:
        raw = bytes.fromhex(line[7:].strip())
        msg = P.parse_message(raw)
    except (ValueError, P.ProtocolError):
        return None
    return raw if msg.type == P.T_DEVICE_INFO else None


def is_bench_firmware(info: bytes) -> bool:
    """Whether a DEVICE_INFO message comes from the diagnostic build (header flag and declared build agree)."""
    msg = P.parse_message(info)
    try:
        declared = P.decode_info(msg.body).get("build")
    except (ValueError, P.ProtocolError, IndexError):
        return False
    return bool(msg.flags & P.F_DIAG_BUILD) and declared == "diagnostic"


def boot_id(info: bytes) -> str | None:
    try:
        return str(P.decode_info(P.parse_message(info).body)["boot_id"])
    except (ValueError, P.ProtocolError, IndexError, KeyError):
        return None


class UsbSerialConnection:
    """One open bench link. Serial I/O runs in a reader thread and in worker threads, never on the event loop."""

    def __init__(
        self,
        port: Any,
        on_disconnect: Callable[[], None],
        device: str,
        on_raw: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._port = port
        self._device = device
        self._on_disconnect = on_disconnect
        self._on_raw = on_raw
        self._write_lock = threading.Lock()
        self._acks: queue.Queue[str] = queue.Queue()
        self._infos: queue.Queue[bytes] = queue.Queue()
        self._on_notification: Callable[[bytes], None] | None = None
        self._lost = threading.Event()
        self._closing = threading.Event()
        self._boot_id: str | None = None
        #: The device declared synthetic records (the SYNTHETIC flag of its DEVICE_INFO): raw samples are too.
        self.synthetic = False
        self._last_rx = time.monotonic()
        self._last_hello = time.monotonic()
        self.counters = {"fragments": 0, "bad_lines": 0, "console_lines": 0, "raw_lines": 0}
        self._reader = threading.Thread(target=self._read_loop, name=f"auralis-usb-{device}", daemon=True)
        self._reader.start()

    # -------------------------------------------------------------------------------- BleConnection
    @property
    def is_connected(self) -> bool:
        return not self._lost.is_set() and not self._closing.is_set()

    @property
    def mtu(self) -> int:
        return LINK_MTU

    async def gatt_profile(self) -> GattProfile:
        # The bench link offers what the gateway reads (INFO) and receives (DATA); it has no COMMAND channel.
        return GattProfile.of([P.UUID_SERVICE], {P.UUID_INFO: ["read"], P.UUID_DATA: ["notify"]})

    async def read_info(self) -> bytes:
        self._drain(self._infos)
        await asyncio.to_thread(self._send, "AURL HELLO")
        try:
            info = await asyncio.to_thread(self._infos.get, True, ACK_TIMEOUT_S)
        except queue.Empty as e:
            raise TransportError("info_read_failed", "the device did not answer with DEVICE_INFO") from e
        if not is_bench_firmware(info):
            raise TransportError(
                "bench_firmware_required", "the USB bench link admits only the diagnostic bench firmware"
            )
        self._boot_id = boot_id(info)
        self.synthetic = bool(P.parse_message(info).flags & P.F_SYNTHETIC)
        return info

    async def start_notifications(self, on_notification: Callable[[bytes], None]) -> None:
        self._on_notification = on_notification
        await self._command("AURL SUB", "sub", "subscribe_failed")

    async def stop_notifications(self) -> None:
        if self.is_connected:
            await self._command("AURL UNSUB", "unsub", "unsubscribe_failed")
        self._on_notification = None

    async def disconnect(self) -> None:
        self._closing.set()
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self._send, "AURL CLOSE")
        await asyncio.to_thread(self._close)

    # -------------------------------------------------------------------------------- internals
    async def open_link(self) -> None:
        await self._command("AURL OPEN", "open", "connect_failed")

    async def _command(self, line: str, ack: str, code: str) -> None:
        self._drain(self._acks)
        await asyncio.to_thread(self._send, line)
        deadline = time.monotonic() + ACK_TIMEOUT_S
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or self._lost.is_set():
                raise TransportError(code, f"no '{ack}' acknowledgement from the device")
            try:
                got = await asyncio.to_thread(self._acks.get, True, min(left, 0.5))
            except queue.Empty:
                continue
            if got == ack:
                return
            if got in ("not_open", "unavailable"):
                raise TransportError(code, f"the device answered '{got}'")

    @staticmethod
    def _drain(q: queue.Queue[Any]) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                q.get_nowait()

    def _send(self, line: str) -> None:
        with self._write_lock:
            try:
                self._port.write((line + "\n").encode("ascii"))
                self._port.flush()
            except Exception as e:
                self._mark_lost("write failed")
                raise TransportError("write_failed", "writing to the serial port failed") from e

    def _close(self) -> None:
        with contextlib.suppress(Exception):
            self._port.close()
        self._reader.join(timeout=2.0)

    def _mark_lost(self, why: str) -> None:
        if self._lost.is_set():
            return
        self._lost.set()
        if not self._closing.is_set():
            _log.info("usb bench link lost: %s", why)
            with contextlib.suppress(Exception):
                self._port.close()
            self._on_disconnect()

    def _read_loop(self) -> None:
        buf = b""
        while not self._lost.is_set() and not self._closing.is_set():
            try:
                chunk = self._port.read(4096)
            except Exception:  # noqa: BLE001 - unplugged, reset, or closed underneath
                self._mark_lost("read failed")
                return
            now = time.monotonic()
            if chunk:
                self._last_rx = now
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    self._on_line(raw.decode("ascii", "replace").strip())
                if len(buf) > MAX_LINE:
                    buf = b""  # a runaway line without a newline: dropped, never decoded
                    self.counters["bad_lines"] += 1
            if now - self._last_rx > DEVICE_SILENCE_S:
                self._mark_lost("device silent")
                return
            if now - self._last_hello >= KEEPALIVE_S:
                self._last_hello = now
                with contextlib.suppress(TransportError):
                    self._send("AURL HELLO")

    def _raw_line(self, line: str) -> None:
        """A bench raw-sample line: kept by the transport in memory for the dashboard, never sent to the gate."""
        sample = parse_raw(line)
        if sample is None:
            self.counters["bad_lines"] += 1
            return
        self.counters["raw_lines"] += 1
        if self._on_raw is not None:
            self._on_raw(sample | {"boot_id": self._boot_id})

    def _on_line(self, line: str) -> None:
        if line.startswith("AURL F "):
            try:
                fragment = bytes.fromhex(line[7:])
            except ValueError:
                self.counters["bad_lines"] += 1
                return
            if not 0 < len(fragment) <= P.ATT_MTU_MAX:
                self.counters["bad_lines"] += 1
                return
            self.counters["fragments"] += 1
            cb = self._on_notification
            if cb is not None:
                cb(fragment)
        elif line.startswith("AURL I "):
            info = parse_info(line)
            if info is None:
                self.counters["bad_lines"] += 1
                return
            current = boot_id(info)
            if self._boot_id is not None and current is not None and current != self._boot_id:
                self._mark_lost("device restarted")
                return
            self._infos.put(info)
        elif line.startswith("AURL R "):
            self._raw_line(line)
        elif line.startswith("AURL S "):
            self._acks.put(line[7:].strip())
            if line[7:].strip() == "closed" and not self._closing.is_set():
                self._mark_lost("device closed the link")
        else:
            self.counters["console_lines"] += 1  # console text and evidence records: not part of the link


class UsbSerialBenchTransport:
    """``port`` restricts the transport to one port (the bench setting); ``serial_module`` / ``list_ports_module``
    replace pyserial in tests."""

    #: Read by ``GatewayService``: this transport is admitted only with the explicit bench authorisation.
    bench_usb_serial: Final = True
    guidance: Final = GUIDANCE

    def __init__(self, port: str | None = None, *, serial_module: Any = None, list_ports_module: Any = None) -> None:
        if serial_module is None or list_ports_module is None:
            serial_module, list_ports_module = _load_pyserial()
        self._serial = serial_module
        self._list_ports = list_ports_module
        if port is not None and not valid_port_name(port):
            raise ValueError("not a serial port name")
        self._port = port
        self.counters = {"probes": 0, "ports_busy": 0, "ports_not_auralis": 0}
        #: The last probe of each port: outcome ("auralis", "busy", "not_auralis") and when (UTC). Diagnostics only.
        self._probes: dict[str, tuple[str, datetime]] = {}
        #: Ports this gateway holds open for a connection; never probed while held.
        self._held: dict[str, UsbSerialConnection] = {}
        #: The bench raw-sample lines of the current connection (memory only, never stored, never sent to the gate).
        self._raw: collections.deque[dict[str, Any]] = collections.deque(maxlen=RAW_KEEP)
        self._raw_port: str | None = None
        self._last_probe_busy = False

    # -------------------------------------------------------------------------------- port management (bench API)
    @property
    def selected_port(self) -> str | None:
        """The one port the transport is restricted to, or None: every Espressif USB port."""
        return self._port

    def select_port(self, port: str | None) -> None:
        """Restrict discovery to ``port`` (None: every Espressif USB port). Only for discovery: a registered device
        keeps the peer reference it was registered under. Not persisted; the setting applies again after a restart."""
        if port is not None and not valid_port_name(port):
            raise ValueError("not a serial port name")
        self._port = port

    def _keep_raw(self, sample: dict[str, Any]) -> None:
        self._raw.append(sample | {"received_at": datetime.now(UTC)})  # deque.append is thread-safe

    def raw_samples(self) -> tuple[str | None, bool, bool, list[dict[str, Any]]]:
        """(port, connected, synthetic, the raw samples of the current connection, oldest first)."""
        port = self._raw_port
        conn = self._held.get(port) if port is not None else None
        return port, port is not None and self._in_use(port), bool(conn and conn.synthetic), list(self._raw)

    def _in_use(self, device: str) -> bool:
        conn = self._held.get(device)
        return conn is not None and conn.is_connected

    def ports(self) -> list[dict[str, Any]]:
        """Every serial port the operating system lists, with what this transport knows about it. Reads the OS
        port list only; nothing is opened."""
        out: list[dict[str, Any]] = []
        for p in self._list_ports.comports():
            device = str(p.device)
            probe = self._probes.get(device)
            vid, pid = getattr(p, "vid", None), getattr(p, "pid", None)
            out.append(
                {
                    "device": device,
                    "description": _text(getattr(p, "description", None)),
                    "manufacturer": _text(getattr(p, "manufacturer", None)),
                    "serial_number": _text(getattr(p, "serial_number", None)),
                    "vid": vid if isinstance(vid, int) else None,
                    "pid": pid if isinstance(pid, int) else None,
                    "espressif": vid == ESPRESSIF_USB_VID,
                    "selected": self._port == device,
                    "in_use_by_gateway": self._in_use(device),
                    "last_probe": None if probe is None else {"outcome": probe[0], "at": probe[1]},
                }
            )
        if self._port is not None and all(p["device"] != self._port for p in out):
            # The configured port is probed even when the OS list does not show it (unplugged, or a virtual port).
            probe = self._probes.get(self._port)
            out.append(
                {
                    "device": self._port,
                    "description": "Configured port, not in the operating system's list",
                    "manufacturer": None,
                    "serial_number": None,
                    "vid": None,
                    "pid": None,
                    "espressif": False,
                    "selected": True,
                    "in_use_by_gateway": self._in_use(self._port),
                    "last_probe": None if probe is None else {"outcome": probe[0], "at": probe[1]},
                }
            )
        return sorted(out, key=lambda x: (not x["espressif"], x["device"]))

    @property
    def kind(self) -> TransportKind:
        # The class "a physical device speaking the AURALIS link protocol": its records are device_live (or
        # device_synthetic), never simulated. The link itself is named by ``link``.
        return TransportKind.PHYSICAL_BLE

    @property
    def link(self) -> str:
        return "usb_serial_bench"

    # -------------------------------------------------------------------------------- ports
    def _candidates(self) -> list[tuple[str, str]]:
        """(peer_ref, device) of the ports this transport may open."""
        if self._port:
            return [(PEER_PORT + self._port, self._port)]
        out = []
        for p in self._list_ports.comports():
            if getattr(p, "vid", None) != ESPRESSIF_USB_VID:
                continue
            sn = getattr(p, "serial_number", None)
            out.append(((PEER_SERIAL + sn) if sn else (PEER_PORT + p.device), p.device))
        return out

    def _resolve(self, peer_ref: str) -> str:
        if peer_ref.startswith(PEER_PORT):
            return peer_ref[len(PEER_PORT) :]
        if peer_ref.startswith(PEER_SERIAL):
            sn = peer_ref[len(PEER_SERIAL) :]
            for p in self._list_ports.comports():
                if getattr(p, "serial_number", None) == sn:
                    return str(p.device)
            raise TransportError("device_not_present", "the device is not plugged in")
        raise TransportError("connect_failed", "not a USB bench link peer")

    def _open(self, device: str) -> Any:
        port = self._serial.Serial()
        port.port = device
        port.baudrate = BAUD
        port.timeout = READ_TIMEOUT_S
        port.write_timeout = 1.0
        # Opening must not toggle the control lines: on ESP32 USB Serial/JTAG an RTS / DTR sequence resets the chip.
        port.dtr = False
        port.rts = False
        try:
            port.open()
        except Exception as e:
            raise TransportError("port_unavailable", "the serial port could not be opened (in use or missing)") from e
        return port

    def _probe(self, device: str) -> bytes | None:
        info = self._probe_once(device)
        outcome = "auralis" if info is not None else ("busy" if self._last_probe_busy else "not_auralis")
        self._probes[device] = (outcome, datetime.now(UTC))
        return info

    def _probe_once(self, device: str) -> bytes | None:
        self.counters["probes"] += 1
        self._last_probe_busy = True
        try:
            port = self._open(device)
        except TransportError:
            self.counters["ports_busy"] += 1
            return None
        try:
            port.reset_input_buffer()
            port.write(b"\nAURL HELLO\n")
            port.flush()
            deadline = time.monotonic() + PROBE_TIMEOUT_S
            buf = b""
            while time.monotonic() < deadline:
                buf += port.read(4096)
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    info = parse_info(raw.decode("ascii", "replace").strip())
                    if info is not None:
                        return info
                if len(buf) > MAX_LINE:
                    buf = b""
        except Exception:  # noqa: BLE001 - the port failed while probing: not listed
            self.counters["ports_busy"] += 1
            return None
        else:
            self.counters["ports_not_auralis"] += 1
            self._last_probe_busy = False
            return None
        finally:
            with contextlib.suppress(Exception):
                port.close()

    # -------------------------------------------------------------------------------- BleTransport
    async def discover(self, timeout_s: float) -> list[DiscoveredPeer]:
        del timeout_s  # a probe is bounded by PROBE_TIMEOUT_S per port
        try:
            candidates = await asyncio.to_thread(self._candidates)
        except Exception as e:
            raise TransportError("discovery_failed", "listing serial ports failed") from e
        found = []
        for peer_ref, device in candidates:
            if self._in_use(device):
                # The gateway holds this port for a live connection: a second open would disturb it. Its device is
                # already known to the gateway, so it is not offered as a new candidate.
                continue
            info = await asyncio.to_thread(self._probe, device)
            if info is not None:
                # The name the discovery service admits (the BLE advertised name): the port is in the peer reference.
                found.append(DiscoveredPeer(peer_ref, P.DEVICE_NAME, None))
        return found

    async def connect(self, peer_ref: str, *, on_disconnect: Callable[[], None], timeout_s: float) -> BleConnection:
        del timeout_s  # every step below is bounded on its own
        device = await asyncio.to_thread(self._resolve, peer_ref)
        port = await asyncio.to_thread(self._open, device)
        self._raw.clear()
        self._raw_port = device
        conn = UsbSerialConnection(port, on_disconnect, device, on_raw=self._keep_raw)
        try:
            await conn.open_link()
        except TransportError:
            conn._closing.set()
            await asyncio.to_thread(conn._close)
            raise
        self._held[device] = conn
        return conn


#: Raw-sample lines kept per connection (one a second): the last two minutes.
RAW_KEEP: Final = 120
#: Keys of an ``AURL R`` line (serial_link_codec.h slk_format_raw) and their bounds; a line outside them is refused.
_RAW_INT: Final = {
    "ms": (0, 2**32 - 1),
    "ir": (0, 0xFFFF),
    "ir_min": (0, 0xFFFF),
    "ir_max": (0, 0xFFFF),
    "ir_n": (0, 0xFFFF),
    "eda_n": (0, 0xFFFF),
    "motion_n": (0, 0xFFFF),
    "hr_n": (0, 0xFFFF),
}
_RAW_FLOAT: Final = {
    "node_v": (-10.0, 10.0),
    "ref_v": (-10.0, 10.0),
    "raw_us": (-1e6, 1e6),
    "eda_us": (-1e6, 1e6),
    "temp_c": (-100.0, 200.0),
    "supply_v": (-10.0, 10.0),
    "motion_g": (0.0, 64.0),
    "hr_bpm": (0.0, 400.0),
    "hr_q": (0.0, 1.0),
}
_RAW_KEYS: Final = (
    "ms",
    "ir",
    "ir_min",
    "ir_max",
    "ir_n",
    "node_v",
    "ref_v",
    "raw_us",
    "eda_us",
    "eda_inv",
    "eda_n",
    "temp_c",
    "supply_v",
    "motion_g",
    "motion_n",
)
#: The bench beat rate, appended all together by newer firmware; an older line without it stays valid (no rate).
_RAW_BEAT_KEYS: Final = ("hr_bpm", "hr_q", "hr_n")


def _raw_value(key: str, text: str) -> int | float | None:
    """One value of an ``AURL R`` line; ValueError when it is not one."""
    if key == "eda_inv":
        bits = int(text, 16)
        if not 0 <= bits < 2**32:
            raise ValueError(key)
        return bits
    if key in _RAW_INT:
        lo, hi = _RAW_INT[key]
        value = int(text)
        if not lo <= value <= hi:
            raise ValueError(key)
        return value
    if text == "nan":
        return None  # a value the firmware does not hold
    f = float(text)
    lo_f, hi_f = _RAW_FLOAT[key]
    if not (math.isfinite(f) and lo_f <= f <= hi_f):
        raise ValueError(key)
    return f


def parse_raw(line: str) -> dict[str, Any] | None:
    """The values of an ``AURL R`` bench raw-sample line, or None when it is not exactly one (every key once, in the
    firmware's order, each within its bound)."""
    if not line.startswith("AURL R ") or len(line) > RAW_LINE_MAX:
        return None
    parts = line[7:].split(" ")
    keys = _RAW_KEYS if len(parts) == len(_RAW_KEYS) else _RAW_KEYS + _RAW_BEAT_KEYS
    if len(parts) != len(keys):
        return None
    out: dict[str, Any] = {"hr_bpm": None, "hr_q": None, "hr_n": 0}
    try:
        for key, part in zip(keys, parts, strict=True):
            name, sep, text = part.partition("=")
            if name != key or not sep or not text:
                return None
            out[key] = _raw_value(key, text)
    except ValueError:
        return None
    return out


#: Longest raw-sample line (serial_link_codec.h SLK_RAW_LINE_MAX).
RAW_LINE_MAX: Final = 320
#: Longest serial port name accepted (the bench port setting has the same bound).
PORT_NAME_MAX: Final = 64


def valid_port_name(name: str) -> bool:
    """A serial port name as the operating system gives it (COM5, /dev/ttyACM0): 1-64 printable characters, no
    whitespace. The same rule as the bench port setting."""
    return 0 < len(name) <= PORT_NAME_MAX and all(c.isprintable() and not c.isspace() for c in name)


def _text(value: Any) -> str | None:
    """A descriptive field of the OS port list, bounded and printable, or None."""
    if not isinstance(value, str) or not value or value == "n/a":
        return None
    return "".join(c for c in value if c.isprintable())[:120] or None
