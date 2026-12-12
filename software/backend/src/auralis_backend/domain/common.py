"""Shared types of the canonical domain contract (backend-data-contracts.md).

Semantics that every record follows:

* **null means unavailable.** A value that the device did not report, could not compute, or withheld is null.
  It is never replaced by 0, by a default or by the last value.
* **origin is explicit.** Every record carries a ``DataOrigin``; synthetic and simulated records are never mixed
  with records of a physical device's own acquisition.
* **time is two-sided.** Device times are device-monotonic milliseconds within one boot; gateway times are UTC
  instants of receipt. A device time is never presented as a precise UTC instant (``TimeEstimate``).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

U32_MAX: Final = 0xFFFFFFFF


class ContractModel(BaseModel):
    """Base of every contract model: unknown fields are refused, instances are immutable, NaN/Infinity refused."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


def _require_utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() != timedelta(0):
        raise ValueError("timestamps must be timezone-aware UTC")
    return v.astimezone(UTC)


def _finite(v: float | None) -> float | None:
    if v is not None and not math.isfinite(v):
        raise ValueError("value must be finite (null means unavailable)")
    return v


#: An aware UTC instant (gateway clock). Naive or non-UTC datetimes are refused.
#: RFC 3339 UTC instant as serialised ("2026-12-01T09:12:00Z", optional fraction). Published in the JSON Schemas
#: so validators that do not check ``format`` still refuse local times and free text.
UTC_TIMESTAMP_PATTERN: Final = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"
UtcTimestamp = Annotated[
    datetime, AfterValidator(_require_utc), Field(json_schema_extra={"pattern": UTC_TIMESTAMP_PATTERN})
]
#: 32-bit device counter or millisecond value.
U32 = Annotated[int, Field(ge=0, le=U32_MAX)]
#: Eight lower-case hex digits (32-bit identifiers and digests as the device reports them).
Hex32 = Annotated[str, Field(pattern=r"^[0-9a-f]{8}$")]
#: A finite float or null (unavailable).
OptionalFinite = Annotated[float | None, AfterValidator(_finite)]
#: Gateway-assigned opaque identifiers.
DeviceId = Annotated[str, Field(pattern=r"^dev_[0-9a-z]{20,40}$")]
SessionId = Annotated[str, Field(pattern=r"^ses_[0-9a-z]{20,40}$")]


class DataOrigin(StrEnum):
    """Where a record comes from. Stored, queried, exported and displayed separately; never mixed."""

    DEVICE_LIVE = "device_live"  # a physical device's own acquisition over a physical transport
    DEVICE_SYNTHETIC = "device_synthetic"  # a physical device emitting SYNTHETIC-flagged fixture data (bench only)
    SIMULATED = "simulated"  # the backend's deterministic simulator


class ValueKind(StrEnum):
    """How a field's value comes about (field catalogue; backend-data-contracts.md)."""

    MEASURED = "measured"  # a sensor quantity reported by the device (after its own conversion)
    ESTIMATED = "estimated"  # a quantity estimated by the device from other measurements
    DERIVED = "derived"  # a feature computed by the device's frozen pipeline
    MODEL_OUTPUT = "model_output"  # an output of the frozen model (uncalibrated logit, decisions)
    DEVICE_STATE = "device_state"  # a state, flag or reason reported by the device
    COUNTER = "counter"  # a cumulative device counter
    TRANSPORT = "transport"  # transport metadata (sequence numbers, flags)
    GATEWAY_DERIVED = "gateway_derived"  # computed by the gateway (receipt time, gaps, freshness)
    APPLICATION = "application"  # entered or configured by the user in the application
    UNCALIBRATED_DIAGNOSTIC = "uncalibrated_diagnostic"  # diagnostic only; not a validated measurement


class Freshness(StrEnum):
    """Application-level freshness of the latest value of a stream (computed at delivery, never stored)."""

    CURRENT = "current"  # newer than the stream's freshness limit
    STALE = "stale"  # older than the limit: shown as stale, never as current
    UNAVAILABLE = "unavailable"  # no value received in this session


class TimeEstimate(ContractModel):
    """UTC interval that contains the instant at which a device event happened.

    The device clock is not synchronised. The gateway bounds a device time by its own receipt time: the event
    happened at most ``latest`` (receipt minus the device-reported age) and, where the device bounds the delivery
    delay of the record, not before ``earliest``. ``method`` names how the bounds were derived:
    ``receipt_upper_bound_only`` (no lower bound) or ``receipt_bounded_provisional_delivery_limit`` (the lower bound
    rests on a provisional delivery limit that has not been physically measured). The bounds are in whole
    milliseconds of the gateway clock, whose own offset to true UTC is unknown."""

    earliest: UtcTimestamp | None = Field(description="Lower bound; null when no lower bound can be derived.")
    latest: UtcTimestamp
    method: str = Field(pattern=r"^[a-z_]+$")

    @model_validator(mode="after")
    def _ordered(self) -> TimeEstimate:
        if self.earliest is not None and self.earliest > self.latest:
            raise ValueError("earliest must not be after latest")
        return self
