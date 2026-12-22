"""Bounded BLE discovery for onboarding: one scan at a time, candidates valid for the scan that found them.

A scan runs as a supervised task over the transport's ``discover`` (the transport reports only advertisers of the
AURALIS service; it never connects). Its outcome becomes the candidate list:

* **Bounded.** A scan lasts ``duration_s`` (1-30 s) plus a grace period, measured on the monotonic clock; at most
  ``CANDIDATE_LIMIT`` candidates are kept (the rest are counted). A scan request while one runs is refused
  (``ScanInProgressError``): no second scan, no queue.
* **Short-lived identifiers.** Each candidate gets a random ``cnd_`` identifier. A new scan replaces every earlier
  candidate (identifiers are "valid for the current scan only"), and candidates expire ``CANDIDATE_TTL_S`` after
  their scan ended. A peer seen twice in one scan is one candidate (its signal strength refreshed).
* **Classified, never trusted.** Only advertisers named ``Auralis`` (the firmware's name) are candidates; others are
  counted as unsupported. A malformed report (no reference, an implausible reference) is dropped and counted. A
  candidate is a visible advertiser: it is not a registered, paired, connected, compatible or admitted device.
* **Private.** The transport's peer reference never leaves this module except to the registry (stored encrypted);
  it is not logged and no identifier is derived from it.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from auralis_ble import protocol as P

from ..gateway.transport import BleTransport, DiscoveredPeer, TransportError
from ..ingestion.metrics import Counters
from ..observability import OperationalEvent, log_event

_log = logging.getLogger("auralis_backend.devices")

CANDIDATE_LIMIT: Final = 32
#: Plausible advertisement RSSI (the contract's range); anything else is reported as unknown.
RSSI_MIN_DBM: Final = -127
RSSI_MAX_DBM: Final = 20
CANDIDATE_TTL_S: Final = 120.0
#: Added to the requested duration before a scan that has not returned is abandoned.
SCAN_GRACE_S: Final = 5.0
ADVERTISED_NAME: Final = P.DEVICE_NAME
MAX_PEER_REF_CHARS: Final = 128
SCAN_TASK: Final = "device-discovery-scan"

GUIDANCE: Final = (
    "Open the pairing window on the wearable and keep it within about one metre of this computer.",
    "The operating system shows the pairing request; AURALIS pairing needs no PIN (Just Works).",
    "A device that is listed has only been seen advertising: it is not registered, paired or checked yet.",
)

DISCOVERY_COUNTERS: Final = (
    "scans_started",
    "scans_completed",
    "scans_failed",
    "scans_refused",
    "scans_cancelled",
    "candidates_listed",
    "candidates_unsupported",
    "candidates_malformed",
    "candidates_dropped",
    "candidates_expired",
)

AdapterState = Literal["available", "unavailable", "permission_denied"]


class DiscoveryUnavailableError(Exception):
    """No scan can run (no transport, or the service is stopping). ``reason`` is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ScanInProgressError(Exception):
    """A scan is already running: no second one is started."""


@dataclass
class Candidate:
    candidate_id: str
    peer_ref: str
    rssi_dbm: int | None
    first_seen_at: datetime


def new_candidate_id() -> str:
    return f"cnd_{secrets.token_hex(12)}"


@dataclass(frozen=True)
class DiscoverySnapshot:
    scanning: bool
    scan_ends_at: datetime | None
    adapter: AdapterState
    candidates: tuple[Candidate, ...]


class DiscoveryService:
    def __init__(
        self,
        transport: BleTransport | None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
        id_factory: Callable[[], str] = new_candidate_id,
    ) -> None:
        self.transport = transport
        self._mono = monotonic
        self._utc = utc_now
        self._new_id = id_factory
        self.counters = Counters(DISCOVERY_COUNTERS)
        self.adapter: AdapterState = "available" if transport is not None else "unavailable"
        self.scanning = False
        self.scan_ends_at: datetime | None = None
        self._candidates: dict[str, Candidate] = {}
        self._valid_until = 0.0
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    # ------------------------------------------------------------------------------------------ scans
    def start(
        self, duration_s: int, spawn: Callable[[str, Coroutine[Any, Any, None]], asyncio.Task[None]]
    ) -> DiscoverySnapshot:
        """Start a scan (``spawn`` runs it as a supervised task). Earlier candidates end now."""
        if self._closed:
            self.counters.add("scans_refused")
            raise DiscoveryUnavailableError("stopping")
        if self.transport is None:
            self.counters.add("scans_refused")
            raise DiscoveryUnavailableError("adapter_unavailable")
        self._settle()
        if self.scanning:
            self.counters.add("scans_refused")
            raise ScanInProgressError
        self._drop_all(expired=False)
        self.scanning = True
        self.scan_ends_at = self._utc() + timedelta(seconds=duration_s)
        self.counters.add("scans_started")
        log_event(_log, OperationalEvent.DEVICE_SCAN_STARTED, duration_s=duration_s)
        try:
            self._task = spawn(SCAN_TASK, self._run(duration_s))
        except (ValueError, RuntimeError) as e:  # the supervisor's refusals (name in use, shut down, full)
            self.scanning = False
            self.scan_ends_at = None
            self.counters.add("scans_refused")
            if isinstance(e, ValueError):
                # the previous scan's task has ended but is not yet released by the supervisor
                raise ScanInProgressError from None
            raise DiscoveryUnavailableError("scan_not_started") from None
        return self.snapshot()

    async def _run(self, duration_s: int) -> None:
        transport = self.transport
        if transport is None:  # start() refuses this; kept for the type checker
            return
        outcome = "failed"
        try:
            peers = await asyncio.wait_for(transport.discover(float(duration_s)), duration_s + SCAN_GRACE_S)
        except asyncio.CancelledError:
            outcome = "cancelled"
            self.counters.add("scans_cancelled")
            raise
        except TransportError as e:
            self.counters.add("scans_failed")
            self.adapter = "permission_denied" if e.code == "permission_denied" else "unavailable"
            log_event(_log, OperationalEvent.DEVICE_SCAN_FAILED, logging.WARNING, code=e.code)
        except TimeoutError:
            self.counters.add("scans_failed")
            log_event(_log, OperationalEvent.DEVICE_SCAN_FAILED, logging.WARNING, code="scan_timeout")
        else:
            outcome = "completed"
            self.adapter = "available"
            if not self._closed:
                self._accept(peers)
            self.counters.add("scans_completed")
            log_event(_log, OperationalEvent.DEVICE_SCAN_COMPLETED, candidates=len(self._candidates))
        finally:
            self.scanning = False
            self.scan_ends_at = None
            self._valid_until = self._mono() + CANDIDATE_TTL_S
            if outcome != "completed":
                self._drop_all(expired=False)

    def _accept(self, peers: list[DiscoveredPeer]) -> None:
        by_peer = {c.peer_ref: c for c in self._candidates.values()}
        now = self._utc()
        for peer in peers:
            ref = getattr(peer, "peer_ref", None)
            if not isinstance(ref, str) or not ref or len(ref) > MAX_PEER_REF_CHARS:
                self.counters.add("candidates_malformed")
                continue
            if peer.name != ADVERTISED_NAME:
                self.counters.add("candidates_unsupported")
                continue
            rssi = peer.rssi if isinstance(peer.rssi, int) and RSSI_MIN_DBM <= peer.rssi <= RSSI_MAX_DBM else None
            known = by_peer.get(ref)
            if known is not None:  # a repeated advertisement of the same peer in this scan
                known.rssi_dbm = rssi if rssi is not None else known.rssi_dbm
                continue
            if len(self._candidates) >= CANDIDATE_LIMIT:
                self.counters.add("candidates_dropped")
                continue
            c = Candidate(self._new_id(), ref, rssi, now)
            self._candidates[c.candidate_id] = c
            by_peer[ref] = c
            self.counters.add("candidates_listed")

    def _drop_all(self, *, expired: bool) -> None:
        if expired and self._candidates:
            self.counters.add("candidates_expired", len(self._candidates))
            log_event(_log, OperationalEvent.DEVICE_CANDIDATES_EXPIRED, candidates=len(self._candidates))
        self._candidates.clear()

    def _settle(self) -> None:
        """A scan task cancelled before it first ran never reaches its own clean-up: end the scan here."""
        task = self._task
        if self.scanning and task is not None and task.done():
            self.scanning = False
            self.scan_ends_at = None
            self._drop_all(expired=False)

    def expire(self) -> None:
        """Forget candidates whose validity ended (called before every read and by the cleanup task)."""
        self._settle()
        if not self.scanning and self._candidates and self._mono() >= self._valid_until:
            self._drop_all(expired=True)

    # ------------------------------------------------------------------------------------------ reads
    def snapshot(self) -> DiscoverySnapshot:
        self.expire()
        return DiscoverySnapshot(
            self.scanning, self.scan_ends_at, self.adapter, tuple(sorted(self._candidates.values(), key=_order))
        )

    def resolve(self, candidate_id: str) -> Candidate | None:
        """The candidate, while it is valid."""
        self.expire()
        return self._candidates.get(candidate_id)

    # -------------------------------------------------------------------------------------- lifecycle
    async def stop(self, timeout_s: float) -> bool:
        """Refuse new scans and end a running one. True when nothing was left running."""
        self._closed = True
        task = self._task
        if task is None or task.done():
            return True
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=timeout_s)
        self._settle()
        return bool(done)


def _order(c: Candidate) -> tuple[int, datetime, str]:
    """Strongest signal first (unknown last), then first seen, then identifier: a stable display order."""
    return (-(c.rssi_dbm if c.rssi_dbm is not None else -1000), c.first_seen_at, c.candidate_id)
