"""Radio transport using bleak (optional dependency, see requirements.txt; install it in an isolated virtual
environment, never in a shared one).

STATUS: written against bleak's public API; NOT RUN against a device in this work (no hardware testing was
performed). Physical verification steps are in the hardware validation guide, BLE section.

Security: the firmware sends nothing until the link is encrypted with LE Secure Connections (it requests bonding).
The device accepts pairing only while its local pairing window is open (120 s; serial 'b' in the normal build,
'K' in the diagnostic build). The device never starts pairing itself: the client does (connect --pair), or, for an
already bonded client, the operating system re-encrypts the link with the stored keys when it reads the encrypted
DEVICE_INFO characteristic. Pairing is Just Works: it encrypts the link but does not protect against an active
man-in-the-middle during pairing.
"""
from __future__ import annotations

import asyncio
import time

from . import protocol as P
from .session import ClientSession


def _now_ms() -> int:
    return int(time.monotonic() * 1000)


async def scan(timeout_s: float = 8.0) -> list:
    from bleak import BleakScanner          # imported here: the decoder and tests do not need bleak
    found = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
    out = []
    for dev, adv in found.values():
        if P.UUID_SERVICE in [u.lower() for u in (adv.service_uuids or [])]:
            out.append({"address": dev.address, "name": adv.local_name or dev.name, "rssi": adv.rssi})
    return out


async def run_session(address: str, on_record, duration_s: float = 60.0, pair: bool = False, query_every_s: float = 0.0):
    """Connects, (optionally) pairs, reads DEVICE_INFO, subscribes to DATA and passes every decoded record to
    on_record(record). Sends only read-only queries."""
    from bleak import BleakClient
    sess = ClientSession()
    async with BleakClient(address) as client:
        if pair:
            await client.pair()
        mtu = getattr(client, "mtu_size", P.ATT_MTU_MIN) or P.ATT_MTU_MIN
        info = await client.read_gatt_char(P.UUID_INFO)
        try:
            msg = P.parse_message(bytes(info))
            on_record({"type": "device_info", "source": "info_characteristic", "t_ms": msg.t_ms,
                       "synthetic": msg.synthetic, "data": P.decode(msg)})
        except P.ProtocolError as e:
            on_record({"type": "error", "where": "info_characteristic", "error": str(e)})

        def handler(_char, value: bytearray):
            for rec in sess.on_notification(bytes(value), _now_ms()):
                on_record(rec)

        await client.start_notify(P.UUID_DATA, handler)
        t_end = time.monotonic() + duration_s
        next_q = time.monotonic() + query_every_s if query_every_s > 0 else None
        while time.monotonic() < t_end and client.is_connected:
            await asyncio.sleep(0.2)
            sess.expire_commands(_now_ms())
            if next_q and time.monotonic() >= next_q:
                for f in sess.make_command("get_comm_diag", _now_ms(), mtu):
                    await client.write_gatt_char(P.UUID_COMMAND, f, response=True)
                next_q = time.monotonic() + query_every_s
        if client.is_connected:
            await client.stop_notify(P.UUID_DATA)
    sess.on_disconnect()
    return sess.stats
