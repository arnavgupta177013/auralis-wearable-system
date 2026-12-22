"""Latest committed inference window and device status per device, with a monotonic receipt time, and the freshness
rule of the live views (backend-data-contracts.md section 6).

The tracker follows the ``CommittedRecordBus``: it sees a record only after the transaction that stored it has
committed, so a live view never shows a value that could still be rolled back. It keeps one value per stream and
device (bounded by the registry size) and records *when, on the monotonic clock,* the value was received: the
instant the gateway's transport callback delivered the notification that completed the record
(``CommittedRecord.received_mono``, carried in memory from the gateway through ingestion and the commit to the bus,
never stored). Every delay after receipt - the gateway's own queue, admission, the ingestion queue, the writer, the
publication and this subscriber - therefore counts towards the value's age, whatever its length; nothing estimates
or truncates it, and the wall clock plays no part. A record the gate held before its connection was assessed carries
the arrival of the first input fed while it could be held (never a later one). A record without a trustworthy
receipt instant (``received_mono`` None: produced by a deadline step) is kept but can never be ``current``. The
gateway and this tracker read the same monotonic clock (``DeviceService``).

**Freshness** (computed at delivery, never stored). A value is ``current`` only when all of these hold:

* it was received during this run of the gateway (values from an earlier run have no monotonic receipt time);
* its monotonic age is within the stream's limit (inference: 3 x ``step_s``; device status: 2 x ``status_period_s``
  of the device's DEVICE_INFO; an unknown or zero period has no limit that can be met);
* the gateway holds an admitting connection (compatible or streaming) to the device **on the same boot** (boot id
  and generation) the value belongs to.

Otherwise a value of the open recording session is ``stale``, and no value is ``unavailable``. A wall-clock change
cannot make a value current: only the monotonic clock measures age.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from ..domain.common import DataOrigin, Freshness
from ..domain.records import DeviceStatusRecord, InferenceWindowRecord
from ..ingestion.bus import CommittedRecordBus, SubscriberOverflowError, SubscriptionClosedError
from ..persistence.batches import CommittedRecord

SUBSCRIPTION_CAPACITY: Final = 1024
#: Inference windows a freshness limit covers (3 x step_s, step 5 s: 15 s).
INFERENCE_LIMIT_STEPS: Final = 3
#: Status periods a freshness limit covers.
STATUS_LIMIT_PERIODS: Final = 2


@dataclass(frozen=True)
class Observed:
    session_id: str
    boot_id: str
    boot_generation: int
    origin: DataOrigin
    received_at: datetime
    #: Monotonic instant of receipt (this run of the gateway); None when no trustworthy instant exists.
    received_mono: float | None
    record: InferenceWindowRecord | DeviceStatusRecord
    #: Device sequence (inference windows) for ordering re-deliveries; None for status.
    seq: int | None


def freshness(
    value_boot: tuple[str, int] | None,
    received_mono: float | None,
    limit_s: float | None,
    now_mono: float,
    live_boot: tuple[str, int] | None,
    *,
    has_value: bool,
) -> Freshness:
    """The freshness rule (module docstring). ``received_mono`` is None for a value from an earlier run."""
    if not has_value:
        return Freshness.UNAVAILABLE
    if (
        received_mono is None
        or limit_s is None
        or limit_s <= 0
        or live_boot is None
        or value_boot != live_boot
        or now_mono - received_mono > limit_s
    ):
        return Freshness.STALE
    return Freshness.CURRENT


def inference_limit_s(step_s: int | None) -> float | None:
    return None if not step_s else float(INFERENCE_LIMIT_STEPS * step_s)


def status_limit_s(status_period_s: int | None) -> float | None:
    return None if not status_period_s else float(STATUS_LIMIT_PERIODS * status_period_s)


class LiveTracker:
    def __init__(
        self,
        bus: CommittedRecordBus,
    ) -> None:
        self._bus = bus
        self.inference: dict[str, Observed] = {}
        self.status: dict[str, Observed] = {}
        self.overflows = 0
        self.observed = 0

    def observe(self, item: CommittedRecord) -> None:
        rec = item.record
        if item.is_conflict or not isinstance(rec, (InferenceWindowRecord, DeviceStatusRecord)):
            return
        p = rec.provenance
        seq = rec.window.device_seq if isinstance(rec, InferenceWindowRecord) else None
        obs = Observed(
            item.session_id, p.boot_id, p.boot_generation, p.origin, p.received_at, item.received_mono, rec, seq
        )
        table = self.inference if isinstance(rec, InferenceWindowRecord) else self.status
        prev = table.get(item.device_id)
        if (
            prev is not None
            and prev.session_id == obs.session_id
            and prev.seq is not None
            and seq is not None
            and seq < prev.seq
        ):
            return  # a late re-delivery of an older window never replaces a newer one
        table[item.device_id] = obs
        self.observed += 1

    def forget_all(self) -> None:
        """After a subscription overflow the tracker may have missed records: forget everything (the views fall
        back to the store, whose values are then ``stale`` until new records arrive)."""
        self.inference.clear()
        self.status.clear()

    async def run(self) -> None:
        """Follow the bus until it closes (supervised task)."""
        while True:
            sub = self._bus.subscribe(SUBSCRIPTION_CAPACITY)
            try:
                while True:
                    self.observe(await sub.get())
            except SubscriberOverflowError:
                self.overflows += 1
                self.forget_all()
            except SubscriptionClosedError:
                return
            except asyncio.CancelledError:
                sub.unsubscribe()
                raise
