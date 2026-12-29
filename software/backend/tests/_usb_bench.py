"""Test support for the USB serial bench transport: the firmware side of the USB bench link, and a substitute for the
pyserial modules.

``BenchFirmware`` answers the link lines of ``firmware/esp32/auralis_model_d/serial_link_codec.h`` the way
``serial_link_esp32.h`` does (HELLO -> ``AURL I``, OPEN -> ``AURL S open``, SUB -> ``AURL S sub`` and a new session,
UNSUB, CLOSE) and sends the fragments of a ``SyntheticWearable`` as ``AURL F <hex>`` lines between console text, as
the diagnostic build prints them. Everything it sends is synthetic (golden protocol vectors with patched sequence
numbers); ``synthetic=False`` drops the SYNTHETIC flag only to test origin rules, never to produce data for a person.

``FakeSerial`` / ``FakeListPorts`` replace ``serial`` and ``serial.tools.list_ports``: each port is a ``FakePort``
holding a ``BenchFirmware`` (or nothing, for a port that never answers), and can be made busy or unplugged.
"""

from __future__ import annotations

import contextlib
import os
import struct
import threading
import time
from dataclasses import dataclass, field

from auralis_ble import protocol as P

import _wire as W
from _synthetic import SYN, SyntheticWearable


def _with_diagnostic_inhibit(body: bytes) -> bytes:
    """A DEVICE_STATUS body as the diagnostic build reports it: the alert manager's ``diagnostic_build`` inhibit is set
    (the golden vectors describe the normal build). The field is found by decoding, never by a fixed offset."""
    bit = 1 << P.AM_INHIBIT.index("diagnostic_build")
    raw = P.decode_status(body)["alert"]["inhibit_raw"]
    for off in range(len(body) - 1):
        if struct.unpack_from("<H", body, off)[0] == raw:
            b = bytearray(body)
            struct.pack_into("<H", b, off, raw | bit)
            try:
                if P.decode_status(bytes(b))["alert"]["inhibit_raw"] == raw | bit:
                    return bytes(b)
            except (ValueError, P.ProtocolError, IndexError):
                continue
    raise AssertionError("inhibit field not found in the status body")


class _Wearable(SyntheticWearable):
    """A synthetic wearable whose records carry the configured flags (SYNTHETIC by default); with DIAG_BUILD its
    status records carry the diagnostic build's alert inhibit, as the firmware's diagnostic build sends them."""

    record_flags: int = SYN

    def _frags(self, type_: int, body: bytes, *, flags: int = SYN) -> list[bytes]:
        del flags
        if type_ == P.T_DEVICE_STATUS and self.record_flags & P.F_DIAG_BUILD:
            body = _with_diagnostic_inhibit(body)
        return super()._frags(type_, body, flags=self.record_flags)


class BenchFirmware:
    """The device side of the bench link. ``write`` receives what the device sends to the host."""

    def __init__(self, *, diagnostic: bool = True, synthetic: bool = True, boot_id: int = 0xB0071D01) -> None:
        self.wearable = _Wearable(info=W.Info(diagnostic=1 if diagnostic else 0, boot_id=boot_id), att_mtu=247)
        # Every message carries DIAG_BUILD in the diagnostic build, as DEVICE_INFO does (ble_link.h diag_build).
        self.wearable.record_flags = (SYN if synthetic else 0) | (P.F_DIAG_BUILD if diagnostic else 0)
        # The cable is never BLE-encrypted and the firmware says so in COMM_DIAG, also right after SUB (ble_link.h).
        self.wearable.link_encrypted = False
        self.diagnostic = diagnostic
        self.synthetic = synthetic
        self.out = bytearray()
        self.lock = threading.Lock()
        self.inbuf = b""
        self.open = False
        self.subscribed = False
        self.lines_seen: list[str] = []
        self.sent_fragments: list[bytes] = []
        self.silent = False  # a hung device: reads nothing, sends nothing
        self.raw_lines = True  # the bench raw-sample line (one per tick here; the firmware sends one a second)
        self._raw_n = 0

    def _send(self, text: str) -> None:
        if self.silent:
            return
        with self.lock:
            self.out += text.encode("ascii")

    def info_message(self) -> bytes:
        flags = (SYN if self.synthetic else 0) | (P.F_DIAG_BUILD if self.diagnostic else 0)
        return self.wearable.info.message(t_ms=self.wearable.t_ms & 0xFFFFFFFF, flags=flags)

    def feed(self, data: bytes) -> None:
        if self.silent:
            return
        self.inbuf += data
        while b"\n" in self.inbuf:
            raw, self.inbuf = self.inbuf.split(b"\n", 1)
            line = raw.decode("ascii", "replace").strip()
            if line:
                self.lines_seen.append(line)
                self._on_line(line)

    def _frags(self, frags: list[bytes]) -> None:
        for f in frags:
            self.sent_fragments.append(f)
            self._send(f"AURL F {f.hex()}\n")

    def _on_line(self, line: str) -> None:
        if not (line == "AURL" or line.startswith("AURL ")):
            self._send("unknown command (h for help)\n")  # a menu command: console text only
            return
        word = line[4:].strip()
        if word == "HELLO":
            self._send(f"AURL I {self.info_message().hex()}\n")
        elif word == "OPEN":
            self.open, self.subscribed = True, False
            self._send("AURL S open\n")
        elif word == "SUB":
            if not self.open:
                self._send("AURL S not_open\n")
                return
            self.subscribed = True
            self._send("AURL S sub\n*** USB bench link: live run while the gateway is subscribed. ***\n")
            self._frags(self.wearable.subscribe())
            self._frags(self.wearable.comm_diag())
        elif word == "UNSUB":
            self.subscribed = False
            self.wearable.unsubscribe()
            self._send("AURL S unsub\n")
        elif word == "CLOSE":
            self.open = self.subscribed = False
            self.wearable.unsubscribe()
            self._send("AURL S closed\n")
        else:
            self._send("AURL S unknown\n")

    def tick(self, windows: int = 1) -> None:
        """Device time advances; while subscribed the records go out, interleaved with an evidence line."""
        frags = self.wearable.advance(windows)
        if self.subscribed:
            self._send('AUR1 {"seq":1,"type":"telemetry","tm":{}} *00000000\n')
            self._frags(frags)
            if self.raw_lines:
                self._send(self.raw_line())

    def raw_line(self) -> str:
        """A bench raw-sample line as serial_link_codec.h slk_format_raw writes it. Synthetic fixture values: a 1 MOhm
        resistor (about 1 uS), a still board (about 1 g), room temperature, a steady IR level."""
        self._raw_n += 1
        k = self._raw_n
        ir = 48000 + (k * 37) % 400
        return (
            f"AURL R ms={self.wearable.t_ms & 0xFFFFFFFF} ir={ir} ir_min={ir - 180} ir_max={ir + 160} ir_n=100 "
            f"node_v=1.2483 ref_v=3.2910 raw_us=1.0104 eda_us={1.0 + (k % 5) * 0.002:.4f} eda_inv=0 eda_n=4 "
            f"temp_c={25.1 + (k % 3) * 0.05:.2f} supply_v=3.291 motion_g={1.0 + (k % 4) * 0.0015:.4f} motion_n=50 "
            f"hr_bpm={72 + k % 3}.0 hr_q=0.95 hr_n=36\n"
        )

    def reboot(self, boot_id: int) -> None:
        self.wearable.reboot(boot_id)
        self.wearable.info = W.Info(diagnostic=1 if self.diagnostic else 0, boot_id=boot_id)
        self.open = self.subscribed = False

    def take(self, n: int) -> bytes:
        with self.lock:
            chunk = bytes(self.out[:n])
            del self.out[:n]
        return chunk


# ---------------------------------------------------------------------------------------------- substitute pyserial
class SerialException(OSError):  # noqa: N818 - the pyserial name
    pass


@dataclass
class FakePort:
    device: str
    vid: int | None = 0x303A
    serial_number: str | None = "64E8333F2A10"
    firmware: BenchFirmware | None = None  # None: a port that never answers (another Espressif program)
    busy: bool = False
    present: bool = True
    opened: int = 0
    control_lines_at_open: list[tuple[bool, bool]] = field(default_factory=list)


class FakeListPorts:
    def __init__(self, ports: list[FakePort]) -> None:
        self.ports = ports

    def comports(self) -> list[FakePort]:
        return [p for p in self.ports if p.present]


class FakeSerial:
    """Module substitute: ``FakeSerial(ports).Serial()`` behaves like ``serial.Serial()`` for the transport."""

    SerialException = SerialException

    def __init__(self, ports: list[FakePort]) -> None:
        self._ports = {p.device: p for p in ports}

    def Serial(self) -> _FakeHandle:  # noqa: N802 - the pyserial name
        return _FakeHandle(self._ports)


class _FakeHandle:
    def __init__(self, ports: dict[str, FakePort]) -> None:
        self._ports = ports
        self.port: str | None = None
        self.baudrate = 9600
        self.timeout: float | None = None
        self.write_timeout: float | None = None
        self.dtr = True
        self.rts = True
        self._p: FakePort | None = None

    def open(self) -> None:
        p = self._ports.get(self.port or "")
        if p is None or not p.present:
            raise SerialException("could not open port: missing")
        if p.busy:
            raise SerialException("could not open port: access denied")
        p.opened += 1
        p.control_lines_at_open.append((self.dtr, self.rts))
        self._p = p

    def _check(self) -> FakePort:
        if self._p is None or not self._p.present:
            raise SerialException("device reports readiness to read but returned no data (unplugged)")
        return self._p

    def write(self, data: bytes) -> int:
        p = self._check()
        if p.firmware is not None:
            p.firmware.feed(data)
        return len(data)

    def flush(self) -> None:
        self._check()

    def reset_input_buffer(self) -> None:
        self._check()

    def read(self, n: int) -> bytes:
        p = self._check()
        end = time.monotonic() + (self.timeout or 0.0)
        while True:
            chunk = p.firmware.take(n) if p.firmware is not None else b""
            if chunk or time.monotonic() >= end:
                return chunk
            time.sleep(0.005)
            p = self._check()

    def close(self) -> None:
        self._p = None


# ---------------------------------------------------------------------------------------------- a real pty (POSIX)
class PtyDevice:
    """``BenchFirmware`` behind a pseudo-terminal, so that real pyserial opens ``self.path`` as a serial port."""

    def __init__(self, firmware: BenchFirmware) -> None:
        import pty  # noqa: PLC0415 - POSIX only, imported when used
        import tty  # noqa: PLC0415

        self.firmware = firmware
        self.master, slave = pty.openpty()
        tty.setraw(slave)
        self.path = os.ttyname(slave)
        self._slave = slave
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        import select  # noqa: PLC0415

        while not self._stop.is_set():
            r, _, _ = select.select([self.master], [], [], 0.01)
            if r:
                try:
                    self.firmware.feed(os.read(self.master, 4096))
                except OSError:
                    return
            out = self.firmware.take(65536)
            if out:
                try:
                    os.write(self.master, out)
                except OSError:
                    return

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        for fd in (self.master, self._slave):
            with contextlib.suppress(OSError):
                os.close(fd)
