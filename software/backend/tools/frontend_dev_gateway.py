"""A long-running loopback gateway for developing and testing the web dashboard without a wearable.

    .venv\\Scripts\\python.exe tools\\frontend_dev_gateway.py
    .venv\\Scripts\\python.exe tools\\frontend_dev_gateway.py --port 8765 --origin http://127.0.0.1:5173

The application is the real one, built the way ``tools/device_api_demo.py`` builds it: ``create_app`` with the default
settings (development profile, production rate limits, console enrolment codes, the encrypted store with keys
protected by Windows DPAPI under a tool-specific entropy, in a fresh temporary directory outside the repository),
served by uvicorn on 127.0.0.1 with the configuration ``serve`` uses. The one substitution is the BLE transport,
injected through ``create_app``: the test suite's scripted synthetic wearable (``tests/_synthetic.py``), golden
protocol vectors with the SYNTHETIC flag over a SIMULATED transport. Every record it produces is stored and served
with origin ``simulated``, and the dashboard labels it "Simulated data". It touches no adapter, serial port or person,
and nothing it produces is evidence about the wearable, its sensors or physiology.

The dashboard then runs its real backend integration against it: enrolment with the code printed below, consent,
discovery, registration, connection, the live snapshot, sessions and their stored windows. ``--drop-every N`` makes
the synthetic link drop every N windows (to see "stale", the gap and the reconnection); ``--withheld-every N`` withholds
every N-th window; ``--outage-attempts K`` makes K reconnection attempts fail after each drop;
``--reboot-every N`` reboots the synthetic wearable (a new boot ends the session); ``--malformed-every N`` sends
malformed fragments, which the gateway must reject.

``--test-key-protector`` (only on platforms without DPAPI) replaces DPAPI with the test suite's reversible stand-in,
whose key is a constant in the repository: anything stored with it is readable by anyone. The store is a temporary
directory deleted at exit unless ``--store DIR`` keeps it (to test a gateway restart). Ctrl+C stops the gateway.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "tests"))  # the synthetic wearable is test support, not part of the package

import uvicorn  # noqa: E402

from _devices import AdvertisingTransport  # noqa: E402
from auralis_backend.__main__ import MAX_HEADER_BYTES  # noqa: E402
from auralis_backend.app import create_app  # noqa: E402
from auralis_backend.gateway import service as gateway_service  # noqa: E402
from auralis_backend.gateway.transport import BleTransport  # noqa: E402
from auralis_backend.observability import configure_logging  # noqa: E402
from auralis_backend.security.keys import DpapiProtector  # noqa: E402
from auralis_backend.settings import Settings  # noqa: E402

ENTROPY = b"auralis-backend/frontend-dev-gateway/v1"
PEER = "syn-dev-1"
LABEL = "SIMULATED: scripted synthetic wearable over a simulated transport; not device data"
BENCH_LABEL = (
    "SYNTHETIC: the USB serial bench transport over a pseudo-terminal with an emulated bench link; device_synthetic "
    "records, not device data"
)


class Console:
    """The gateway console: enrolment codes are printed here, as ``serve`` prints them."""

    def __call__(self, message: str) -> None:
        sys.stdout.write(message)
        sys.stdout.flush()


async def pump(transport: AdvertisingTransport, args: argparse.Namespace) -> None:
    """Advances the synthetic wearable one 5 s window per step; delivered only while the gateway is subscribed."""
    n = 0
    boot = 1
    while True:
        await asyncio.sleep(args.step_s)
        transport.emit(PEER, 1)
        n += 1
        if args.malformed_every and n % args.malformed_every == 0:
            print(f"[dev-gateway] sending malformed fragments after window {n}", flush=True)
            transport.send(PEER, transport.wearables[PEER].malformed())
        if args.drop_every and n % args.drop_every == 0:
            conn = transport.active.get(PEER)
            if conn is not None:
                # the next reconnection attempts fail, so the outage lasts through the gateway's back-off
                transport.faults[PEER].connect_failures = args.outage_attempts
                print(f"[dev-gateway] dropping the synthetic link after window {n}", flush=True)
                with contextlib.suppress(Exception):
                    conn.drop_link()
        if args.reboot_every and n % args.reboot_every == 0:
            boot += 1
            print(f"[dev-gateway] rebooting the synthetic wearable (boot {boot}) after window {n}", flush=True)
            transport.wearables[PEER].reboot(boot)
            conn = transport.active.get(PEER)
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.drop_link()


async def pump_bench(device: Any, args: argparse.Namespace) -> None:
    """The emulated firmware advances one window per step; it sends only while the gateway is subscribed."""
    while True:
        await asyncio.sleep(args.step_s)
        device.firmware.tick(1)


async def run(args: argparse.Namespace) -> None:
    if args.test_key_protector:
        if os.name == "nt":
            raise SystemExit("--test-key-protector is refused on Windows: use DPAPI")
        from _store import FakeProtector  # noqa: PLC0415 - test support, only on request

        protector = FakeProtector(b"frontend-dev-gateway")
        print("[dev-gateway] WARNING: test key protector; the temporary store is not protected", flush=True)
    else:
        protector = DpapiProtector(entropy=ENTROPY)

    keep = args.store is not None
    root = Path(args.store) if keep else Path(tempfile.mkdtemp(prefix="auralis-dev-gateway-"))
    bench_device = None
    bench_extra: dict[str, object] = {}
    transport: BleTransport
    scripted: AdvertisingTransport | None = None
    if args.usb_bench_emulator:
        # The USB serial bench transport itself, over a pseudo-terminal behind which the firmware's bench link is
        # emulated (tests/_usb_bench.py). SYNTHETIC-flagged records: stored as device_synthetic, never device_live.
        from _usb_bench import BenchFirmware, PtyDevice  # noqa: PLC0415 - POSIX test support, only on request
        from auralis_backend.gateway.usb_serial_bench import UsbSerialBenchTransport  # noqa: PLC0415

        bench_device = PtyDevice(BenchFirmware(synthetic=True))
        transport = UsbSerialBenchTransport(bench_device.path)
        bench_extra = {
            "bench_usb_serial": True,
            "bench_usb_serial_port": bench_device.path,
            "ble_allow_synthetic_device_data": True,
        }
        print(f"[dev-gateway] USB bench link emulated on {bench_device.path} (synthetic records)", flush=True)
    else:
        scripted = AdvertisingTransport()
        wearable = scripted.add(PEER)
        wearable.withheld_every = args.withheld_every
        transport = scripted
    settings = Settings(
        storage_enabled=True,
        storage_dir=root / "store",
        cors_allowed_origins=tuple(args.origin),
        log_format="text",
        log_level="INFO",
        **bench_extra,  # type: ignore[arg-type]
    )
    app = create_app(
        settings,
        key_protector=protector,
        enrolment_console=Console(),
        transport=transport,
        dedicated_process=True,
    )
    configure_logging(settings.log_level, settings.log_format)
    config = uvicorn.Config(
        app,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
        http="h11",
        h11_max_incomplete_event_size=MAX_HEADER_BYTES,
        timeout_graceful_shutdown=int(settings.shutdown_timeout_s),
    )
    server = uvicorn.Server(config)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", args.port))
    print(f"[dev-gateway] {BENCH_LABEL if bench_device is not None else LABEL}", flush=True)
    print(f"[dev-gateway] physical collection authorised: {gateway_service.PHYSICAL_COLLECTION_AUTHORISED}", flush=True)
    print(f"[dev-gateway] http://127.0.0.1:{args.port} for {', '.join(args.origin)}; store {root}", flush=True)
    if scripted is not None:
        pumping = asyncio.get_running_loop().create_task(pump(scripted, args))
    else:
        pumping = asyncio.get_running_loop().create_task(pump_bench(bench_device, args))
    try:
        await server.serve(sockets=[sock])
    finally:
        pumping.cancel()
        if bench_device is not None:
            bench_device.close()
        if not keep:
            shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--origin", action="append", help="allowed browser origin (repeatable); default http://127.0.0.1:5173"
    )
    parser.add_argument("--step-s", type=float, default=5.0, help="seconds of wall time per synthetic 5 s window")
    parser.add_argument("--drop-every", type=int, default=0, help="drop the synthetic link every N windows (0: never)")
    parser.add_argument(
        "--malformed-every", type=int, default=0, help="send malformed fragments every N windows (0: never)"
    )
    parser.add_argument("--withheld-every", type=int, default=0, help="withhold every N-th window (0: none)")
    parser.add_argument("--outage-attempts", type=int, default=0, help="failed reconnection attempts after each drop")
    parser.add_argument("--reboot-every", type=int, default=0, help="reboot the synthetic wearable every N windows")
    parser.add_argument(
        "--usb-bench-emulator",
        action="store_true",
        help="POSIX: run the USB serial bench transport against an emulated bench link on a pseudo-terminal",
    )
    parser.add_argument("--store", help="keep the store in this directory across runs (to test a gateway restart)")
    parser.add_argument(
        "--test-key-protector", action="store_true", help="platforms without DPAPI only; see the module notes"
    )
    args = parser.parse_args(argv)
    args.origin = args.origin or ["http://127.0.0.1:5173"]
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
