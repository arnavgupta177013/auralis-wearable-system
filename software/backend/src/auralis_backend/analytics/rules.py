"""The rules of the session analytics and trends, as functions of values that were already read.

Nothing here classifies a window, smooths a decision or fills anything in. The input is what the device decided and the
gateway stored: the inference state of each window and, for a valid one, its smoothed alert. A window that is withheld,
not ready or missing is never a negative one, and a share without a denominator is null, never zero.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, NamedTuple

from ..ble.mapping import METHOD_UPPER_BOUND_ONLY
from ..domain.application import WithheldReasonCount
from ..domain.common import DataOrigin, TimeEstimate
from ..domain.telemetry import REASON_NAMES

Bucket = Literal["hour", "day"]
Interruption = Literal["none", "withheld_window", "not_ready", "data_gap", "session_end"]
Interval = tuple[datetime, datetime]

#: Buckets of one trend request (application-api-contract.md section 1.4).
MAX_BUCKETS: Final = 366
#: Episodes of one summary. An episode needs a positive window of its own, so a session of up to 20,000 valid windows
#: (27 hours; a day has 17,280) cannot exceed it, whatever was lost. One that does is refused, never shortened.
MAX_EPISODES: Final = 20_000
_STEP: Final[Mapping[Bucket, timedelta]] = {"hour": timedelta(hours=1), "day": timedelta(days=1)}
#: Hours and days are counted from here, a midnight, so buckets are aligned to UTC hours and days.
_ORIGIN: Final = datetime.min.replace(tzinfo=UTC)
_TICK: Final = timedelta(microseconds=1)


def fraction(positive: int, valid: int) -> float | None:
    """``positive / valid``; null when no window was valid."""
    return positive / valid if valid else None


# ------------------------------------------------------------------------------------------------ episodes
class TooManyEpisodesError(Exception):
    """A session has more runs of positive windows than one answer may hold."""


class Run(NamedTuple):
    """Consecutive windows by device sequence number, both ends included."""

    first: int
    last: int

    @property
    def windows(self) -> int:
        return self.last - self.first + 1


@dataclass(frozen=True)
class Follower:
    """What is known about the window after a run: its inference state if it is stored (a stored valid window after a
    run is a negative one), otherwise whether the device is known to have produced a later window."""

    state: str | None
    later_window: bool = False


def positive_runs(sequence: Iterable[int], limit: int = MAX_EPISODES) -> list[Run]:
    """The maximal runs of consecutive sequence numbers in ``sequence`` (ascending, without repetition).

    The device numbers every window it completes, connected or not, so a number that is absent is a window nobody
    observed: a run ends there. There are at most as many runs as numbers, and exactly as many when no two of them are
    neighbours. ``sequence`` is not held, and not read any further once a run more than ``limit`` begins
    (``TooManyEpisodesError``)."""
    runs: list[Run] = []
    first = last = -1
    for seq in sequence:
        if first < 0:
            first = seq
        elif seq != last + 1:
            runs.append(Run(first, last))
            if len(runs) == limit:
                raise TooManyEpisodesError
            first = seq
        last = seq
    if first >= 0:
        runs.append(Run(first, last))
    return runs


_ENDS: Final[Mapping[str, Interruption]] = {
    "valid": "none",
    "withheld": "withheld_window",
    "not_ready": "not_ready",
}


def interrupted_by(after: Follower) -> Interruption:
    """Why a run ends, from the window directly after it alone. ``none``: the device reported a negative smoothed alert,
    so the end was observed. A withheld window and one that is not ready carry no decision, for different reasons."""
    if after.state is not None:
        return _ENDS[after.state]
    return "data_gap" if after.later_window else "session_end"


def episode_interval(first: TimeEstimate, last: TimeEstimate) -> TimeEstimate:
    """Bounds from the end of the first window to the end of the last one. Without a lower bound for the first window,
    or when a step of the gateway clock put the bounds in the wrong order, no lower bound is claimed."""
    if first.earliest is not None and first.earliest <= last.latest:
        return TimeEstimate(earliest=first.earliest, latest=last.latest, method=first.method)
    return TimeEstimate(earliest=None, latest=max(first.latest, last.latest), method=METHOD_UPPER_BOUND_ONLY)


# ------------------------------------------------------------------------------------------------- reasons
def withheld_reasons(windows_by_bits: Mapping[int, int]) -> list[WithheldReasonCount]:
    """How many withheld windows carry each reason, most frequent first, ties in the order of the device's reason bits.
    A window can carry several reasons and is counted under each of them."""
    counts: Counter[int] = Counter()
    for bits, windows in windows_by_bits.items():
        for i in range(len(REASON_NAMES)):
            if bits >> i & 1:
                counts[i] += windows
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [WithheldReasonCount(reason=REASON_NAMES[i], windows=n) for i, n in ordered]


# ------------------------------------------------------------------------------------------------- buckets
def bucket_count(start: datetime, end: datetime, bucket: Bucket) -> int:
    """How many UTC hours or days ``[start, end)`` touches, without enumerating them."""
    step = _STEP[bucket]
    return (end - _TICK - _ORIGIN) // step - (start - _ORIGIN) // step + 1


def trend_buckets(start: datetime, end: datetime, bucket: Bucket) -> list[Interval]:
    """``[start, end)`` divided at UTC hours or days. The first and the last interval are cut at the requested bounds,
    so each one states exactly the time it counts."""
    step = _STEP[bucket]
    out: list[Interval] = []
    while start < end:
        rest = step - (start - _ORIGIN) % step
        stop = start + rest if rest < end - start else end
        out.append((start, stop))
        start = stop
    return out


def whole_hours(interval: Interval) -> tuple[Interval | None, list[Interval]]:
    """The UTC hours ``interval`` covers whole, and the rest at its ends: at most two parts, each inside one hour."""
    start, end = interval
    hour = _STEP["hour"]
    to_next = (_ORIGIN - start) % hour
    if to_next >= end - start:  # no hour begins in it
        return None, [interval]
    first, last = start + to_next, end - (end - _ORIGIN) % hour
    rest = [part for part in ((start, first), (last, end)) if part[0] < part[1]]
    return ((first, last) if first < last else None), rest


# --------------------------------------------------------------------------------------------- limitations
_VERIFICATION: Final[Mapping[DataOrigin, str]] = {
    DataOrigin.DEVICE_LIVE: "Physical hardware behaviour has not been verified for this record set.",
    DataOrigin.DEVICE_SYNTHETIC: "The records are synthetic test data sent by a device; nothing was measured.",
    DataOrigin.SIMULATED: "Physical hardware behaviour has not been verified for this record set (simulated).",
}


def limitations(
    *,
    origin: DataOrigin,
    observed: int,
    valid: int,
    missing: int,
    unobserved_ms: int | None,
    conflicts: int,
    open_: bool,
) -> list[str]:
    """The limits shown with a summary: what the model detects, what the shares leave out, how exact the times are."""
    unobserved = (
        "the device reported no duration without a connection"
        if unobserved_ms is None
        else f"{unobserved_ms / 1000:.0f} s without a connection were not observed"
    )
    out = [
        "Model D detects a pattern resembling the WESAD laboratory stressor response; it does not diagnose stress, "
        "anxiety or panic.",
        f"Shares are of valid windows only; {observed - valid} of {observed} observed windows were not valid, "
        f"{missing} were reported missing, and {unobserved}.",
        "The score is an uncalibrated logit compared with a fixed threshold; neither it nor a share of windows is a "
        "probability.",
        "Device and gateway clocks are not synchronised: episode times are bounds on the gateway clock, and a lower "
        "bound rests on an assumed delivery limit that has not been measured.",
        _VERIFICATION[origin],
    ]
    if conflicts:
        out.append(
            f"{conflicts} conflicting re-deliveries of windows are stored but not counted; the first delivery counts."
        )
    if open_:
        out.append("The session is still open: its summary, and the end of its last episode, can still change.")
    return out
