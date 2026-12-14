"""Gate test harness: a deterministic clock and a driver that frames and fragments messages as the firmware does."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from auralis_ble import protocol as P

import _wire as W
from auralis_backend.ble.compatibility import CompatibilityPolicy, GattProfile, TransportKind
from auralis_backend.ble.gate import DeviceLink, GateLimits, GateResult


class Clock:
    """Deterministic UTC clock: each read advances by 1 ms so receipt instants are distinct and ordered."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


def counting_ids() -> Callable[[str], str]:
    n = itertools.count(1)
    return lambda prefix: f"{prefix}_{next(n):024x}"


@dataclass
class Harness:
    """Drives one DeviceLink the way a transport adapter would: framing and fragmentation as the firmware does."""

    link: DeviceLink
    now_ms: int = 0
    tx_seq: int = 0
    att_mtu: int = 23
    log: list[GateResult] = field(default_factory=list)

    def _keep(self, r: GateResult) -> GateResult:
        self.log.append(r)
        return r

    def connect(self, gatt: GattProfile | None = None) -> GateResult:
        out = GateResult()
        out.extend(self.link.connecting())
        out.extend(self.link.connected(self.now_ms, gatt or GattProfile.documented()))
        self.tx_seq = 0
        return self._keep(out)

    def read_info(self, info: W.Info | bytes, **kw: object) -> GateResult:
        raw = info if isinstance(info, bytes) else info.message(**kw)  # type: ignore[arg-type]
        return self._keep(self.link.info_characteristic(raw, self.now_ms))

    def send(self, type_: int, body: bytes, *, flags: int = 0, minor: int = 3, t_ms: int | None = None) -> GateResult:
        msg = P.build_message(type_, body, self.now_ms if t_ms is None else t_ms, flags, minor)
        return self.send_raw(msg)

    def send_raw(self, msg: bytes) -> GateResult:
        out = GateResult()
        for frag in P.build_fragments(msg, self.tx_seq, self.att_mtu):
            out.extend(self.link.notification(frag, self.now_ms))
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        return self._keep(out)

    def skip_seq(self, n: int = 1) -> None:
        self.tx_seq = (self.tx_seq + n) & 0xFFFF

    def session_start(self, **kw: object) -> GateResult:
        return self.send(P.T_SESSION_START, W.session_start_body(**kw))  # type: ignore[arg-type]

    def advance(self, ms: int) -> GateResult:
        self.now_ms += ms
        return self._keep(self.link.tick(self.now_ms))

    def stream_up(self, info: W.Info | None = None, **session: object) -> GateResult:
        """Connect, read INFO, start a session: the path of a compatible device."""
        out = GateResult()
        out.extend(self.connect())
        out.extend(self.read_info(info or W.Info()))
        out.extend(self.session_start(**session))
        return out


def new_harness(
    clock: Clock | None = None,
    *,
    transport: TransportKind = TransportKind.PHYSICAL_BLE,
    policy: CompatibilityPolicy | None = None,
    limits: GateLimits | None = None,
) -> Harness:
    link = DeviceLink(
        "peer-synthetic-01",
        transport=transport,
        policy=policy,
        limits=limits,
        utc_now=clock or Clock(),
        id_factory=counting_ids(),
    )
    return Harness(link)
