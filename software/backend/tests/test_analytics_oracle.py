"""The analytics compared with an independent calculation.

``Ledger`` is that calculation. It is told what the simulated device sent and when the gateway received it, and never
looks at the store: plain loops over the deliveries, no SQL, and none of the functions of ``analytics/``,
``persistence/analytics.py`` or the coverage totals. Seeded sequences of device and gateway behaviour are played through
the real gate and store; then every session's summary and trends over random ranges are compared with the ledger's.

Everything is synthetic. ``device_live`` is only a label of the simulated link (tests/_sessions.py).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from auralis_ble import protocol as P

import _wire as W
from _analytics import CALIBRATION_KIND, Consent, window_body
from _sessions import STEP_MS, Recorder, recording
from _store import hours_counted_from_records, stored_hours
from auralis_backend.analytics.service import AnalyticsService, TrendQuery
from auralis_backend.ble.gate import GateResult
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.store import TelemetryStore
from auralis_backend.sessions.service import SessionService
from test_device_cancellation import principal

#: Device order of the reason names, written out from the telemetry contract (not imported from the domain).
REASONS = (
    "not_calibrated",
    "calibrating",
    "ppg_insufficient_data",
    "ppg_contact",
    "ppg_saturated",
    "ppg_discontinuity",
    "ppg_stale",
    "ppg_flat_railed",
    "ppg_low_quality",
    "hr_missing",
    "eda_insufficient_data",
    "eda_invalid_sample",
    "eda_flat",
    "eda_low",
    "nonfinite_feature",
    "ppg_rate_implausible",
    "ppg_clock_unlocked",
    "ppg_no_pulse_evidence",
)
OUTCOMES = ("none", "accepted", "rejected", "interrupted")


#: Windows whose smoothed decision is positive (``n``: against the decision of the window alone; ``_analytics.py``).
POSITIVE = "Pn"


@dataclass
class Delivery:
    letter: str
    reasons: int
    received: datetime
    earliest: datetime | None
    latest: datetime


@dataclass
class Boot:
    """What the ledger knows about one boot of one device."""

    device: str
    origin: str
    first: dict[int, Delivery] = field(default_factory=dict)
    contents: dict[int, set[bytes]] = field(default_factory=dict)
    conflicts: int = 0
    produced: int = 0  # sequence numbers the device is known to have used
    calibrations: dict[str, int] = field(default_factory=dict)

    def deliver(self, seq: int, body: bytes, d: Delivery) -> None:
        known = self.contents.setdefault(seq, set())
        if body in known:
            return
        if known:
            self.conflicts += 1
        else:
            self.first[seq] = d
        known.add(body)
        self.produced = max(self.produced, seq + 1)

    # ------------------------------------------------------------------------------------- expectations
    def tally(self, deliveries: list[Delivery]) -> dict[str, Any]:
        valid = [d for d in deliveries if d.letter in "PNpn"]
        positive = [d for d in valid if d.letter in POSITIVE]
        return {
            "windows": {
                "observed": len(deliveries),
                "valid": len(valid),
                "withheld": sum(d.letter == "W" for d in deliveries),
                "not_ready": sum(d.letter == "R" for d in deliveries),
            },
            "positive_smoothed_windows": len(positive),
            "positive_fraction_of_valid": len(positive) / len(valid) if valid else None,
        }

    def episodes(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for seq in range(self.produced + 1):  # one step per window the device produced, received or not
            here, before = self.first.get(seq), self.first.get(seq - 1)
            if here is not None and here.letter in POSITIVE:
                if before is None or before.letter not in POSITIVE:
                    out.append({"from": seq, "opening": here})
                out[-1] |= {"to": seq, "closing": here}
            elif before is not None and before.letter in POSITIVE:
                if here is not None:
                    out[-1]["why"] = {"N": "none", "p": "none", "W": "withheld_window", "R": "not_ready"}[here.letter]
                else:
                    out[-1]["why"] = "data_gap" if seq < self.produced else "session_end"
        return out

    def summary(self) -> dict[str, Any]:
        reasons = [0] * len(REASONS)
        for d in self.first.values():
            for bit in range(len(REASONS)):
                reasons[bit] += d.letter == "W" and bool(d.reasons & (1 << bit))
        ranked = sorted((-n, bit) for bit, n in enumerate(reasons) if n)
        episodes = []
        for e in self.episodes():
            opening, closing = e["opening"], e["closing"]
            ordered = opening.earliest is not None and opening.earliest <= closing.latest
            interval = {
                "earliest": opening.earliest if ordered else None,
                "latest": closing.latest if ordered else max(opening.latest, closing.latest),
            }
            episodes.append((e["from"], e["to"], e["to"] - e["from"] + 1, e["why"], interval))
        return self.tally(list(self.first.values())) | {
            "episodes": episodes,
            "withheld_reasons": [(REASONS[bit], -n) for n, bit in ranked],
            "calibration_outcomes": self.calibrations,
            "conflicts": self.conflicts,
        }


class Player:
    """One device: plays random behaviour and keeps the ledger."""

    def __init__(self, store: TelemetryStore, name: str, origin: str, rng: random.Random, start: datetime) -> None:
        self.rec = Recorder(store, name, origin=origin, start=start)
        self.rng, self.origin = rng, origin
        self.boots: dict[str, Boot] = {}
        self.ends: dict[int, int] = {}
        self.boot_up()

    @property
    def boot(self) -> Boot:
        return self.boots[self.sid]

    def boot_up(self, *, same_identifier: bool = False) -> None:
        if same_identifier:
            if self.rec.h.link.conn is not None:
                self.rec.disconnect()
            self.rec.seq = self.rec.event_seq = self.rec.ble_session = 0
            self.rec.h.now_ms = 1000
            self.rec.connect()
        else:
            self.rec.boot()
        self.sid, self.ends = self.rec.session_id, {}
        self.boots[self.sid] = Boot(self.rec.device_id, self.origin)

    def _send(self, out: GateResult, seq: int, letter: str, reasons: int, end: int) -> None:
        body = window_body(letter, seq, end % 2**32, reasons)
        r = self.rec.send(P.T_INFERENCE, body)
        assert len(r.admitted) == 1, r.rejections
        record: Any = r.admitted[0]
        bounds = record.window_end
        d = Delivery(letter, reasons, record.provenance.received_at, bounds.earliest, bounds.latest)
        self.boot.deliver(seq, body, d)
        out.extend(r)

    def _letter(self, mix: str) -> tuple[str, int]:
        letter = self.rng.choice(mix)
        bits = self.rng.sample(range(len(REASONS)), self.rng.randint(1, 3)) if letter in "WR" else []
        return letter, sum(1 << b for b in bits)

    def windows(self, n: int, mix: str, loss: float = 0.0) -> None:
        out = GateResult()
        for _ in range(n):
            self.rec.h.now_ms += STEP_MS
            self.rec.later(seconds=5)
            seq, self.rec.seq = self.rec.seq, self.rec.seq + 1
            self.ends[seq] = self.rec.h.now_ms
            if self.rng.random() >= loss:
                self._send(out, seq, *self._letter(mix), self.ends[seq])
        self.rec.commit(out)

    def exactly(self, letters: str) -> None:
        """These windows; ``x`` is produced and never received."""
        out = GateResult()
        for letter in letters:
            self.rec.h.now_ms += STEP_MS
            self.rec.later(seconds=5)
            seq, self.rec.seq = self.rec.seq, self.rec.seq + 1
            self.ends[seq] = self.rec.h.now_ms
            if letter != "x":
                self._send(out, seq, letter, 1 << 3 if letter in "WR" else 0, self.ends[seq])
        self.rec.commit(out)

    def again(self) -> None:
        """Deliver an earlier window once more, or one that was lost: the same content, or another."""
        if not self.ends:
            return
        out = GateResult()
        self.rec.h.now_ms += 1
        seq = self.rng.choice(sorted(self.ends))
        known = self.boot.first.get(seq)
        if known is not None and self.rng.random() < 0.4:
            self._send(out, seq, known.letter, known.reasons, self.ends[seq])
        else:
            self._send(out, seq, *self._letter("PNpnWR"), self.ends[seq])
        self.rec.commit(out)

    def reconnect(self) -> None:
        missed = self.rng.choice((0, 0, 1, 4))
        self.rec.disconnect()
        self.rec.lose(missed).later(seconds=self.rng.choice((1, 5 * missed + 1, 4000)))
        self.rec.connect(inference_missed=missed, disconnected_ms=STEP_MS * missed)
        self.boot.produced = max(self.boot.produced, self.rec.seq)  # the session start says so

    def calibrate(self) -> None:
        outcome = self.rng.randrange(len(OUTCOMES))
        self.rec.h.now_ms += 1
        body = W.event_body(seq=self.rec.event_seq, kind=CALIBRATION_KIND, a=outcome, t_ms=self.rec.h.now_ms % 2**32)
        self.rec.event_seq += 1
        self.rec.commit(self.rec.send(P.T_EVENT, body))
        count = self.boot.calibrations
        count[OUTCOMES[outcome]] = count.get(OUTCOMES[outcome], 0) + 1

    def step(self) -> None:
        action = self.rng.random()
        if action < 0.5:
            mix = self.rng.choice(("P", "N", "W", "R", "PN", "PPPN", "PNWR", "PPPPPW", "NNNR", "PnnpN"))
            self.windows(self.rng.randint(1, 30), mix, self.rng.choice((0, 0, 0.1, 0.5)))
        elif action < 0.65:
            self.again()
        elif action < 0.75:
            self.reconnect()
        elif action < 0.82:
            self.calibrate()
        elif action < 0.88:
            self.rec.later(hours=self.rng.choice((1, 7, 26, 24 * 40)))
        elif action < 0.91:
            self.rec.later(hours=-self.rng.choice((1, 25)))  # the gateway clock is set back
        elif action < 0.97:
            self.boot_up(same_identifier=self.rng.random() < 0.4)
            if self.rng.random() < 0.3:  # that boot ends before it had a valid window
                self.windows(self.rng.randint(1, 6), "WR")
                self.boot_up()
        else:  # the clock is set back within a run of positive windows
            self.windows(3, "P")
            self.rec.later(hours=-2)
            self.windows(3, "P")


class Subject:
    """The production analytics on a store, called without HTTP."""

    def __init__(self, store: TelemetryStore) -> None:
        sessions = SessionService(storage_enabled=True)
        sessions.start(store, object())  # type: ignore[arg-type] - no annotation is written
        self.svc = AnalyticsService(sessions, Consent())

    def summary(self, sid: str) -> dict[str, Any]:
        got = json.loads(asyncio.run(self.svc.session_summary(principal(), sid)))
        disclosed = [x for x in got["limitations"] if "conflicting" in x]
        return {
            "windows": got["coverage"]["windows"],
            "positive_smoothed_windows": got["positive_smoothed_windows"],
            "positive_fraction_of_valid": got["positive_fraction_of_valid"],
            "episodes": [
                (
                    e["first_device_seq"],
                    e["last_device_seq"],
                    e["windows"],
                    e["interrupted_by"],
                    {k: None if e["interval"][k] is None else when(e["interval"][k]) for k in ("earliest", "latest")},
                )
                for e in got["alert_episodes"]
            ],
            "withheld_reasons": [(r["reason"], r["windows"]) for r in got["withheld_reasons"]],
            "calibration_outcomes": got["calibration_outcomes"],
            "conflicts": int(disclosed[0].split()[0]) if disclosed else 0,
        }

    def trend(self, device: str, start: datetime, end: datetime, bucket: Any, origin: str = "device_live") -> list[Any]:
        query = TrendQuery(device, start, end, bucket, DataOrigin(origin))
        got = json.loads(asyncio.run(self.svc.trends(principal(), query)))
        return [b | {"start": when(b["start"]), "end": when(b["end"])} for b in got]


def when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def expected_trend(
    boots: list[Boot], device: str, start: datetime, end: datetime, bucket: str, *, origin: str
) -> list[dict[str, Any]]:
    """Calendar arithmetic on the fields of each time, one bucket after the other."""
    mine = [d for b in boots if b.device == device and b.origin == origin for d in b.first.values()]
    out = []
    while start < end:
        floor = start.replace(minute=0, second=0, microsecond=0)
        nxt = floor + timedelta(hours=1) if bucket == "hour" else floor.replace(hour=0) + timedelta(days=1)
        stop = min(nxt, end)
        inside = [d for d in mine if start <= d.received < stop]
        out.append({"start": start, "end": stop} | Boot("", "").tally(inside))
        start = stop
    return out


# ------------------------------------------------------------------------------------------ generated cases
def compare(store: TelemetryStore, players: list[Player], rng: random.Random, ranges: int = 6) -> tuple[int, int]:
    subject = Subject(store)
    with store.reader().snapshot() as conn:
        assert stored_hours(conn) == hours_counted_from_records(conn)
    boots = [b for p in players for b in p.boots.values()]
    for p in players:
        for sid, boot in p.boots.items():
            assert subject.summary(sid) == boot.summary(), sid
    received = sorted(d.received for b in boots for d in b.first.values())
    counted = 0
    for p in players:
        for _ in range(ranges):
            bucket = rng.choice(("hour", "day"))
            longest = timedelta(hours=365) if bucket == "hour" else timedelta(days=365)
            around = rng.choice(received) if received else datetime(2028, 2, 28, tzinfo=UTC)
            start = around - rng.choice((timedelta(0), timedelta(microseconds=1), timedelta(hours=rng.random() * 90)))
            if rng.random() < 0.4:
                start = start.replace(minute=0, second=0, microsecond=0)
            end = start + max(timedelta(microseconds=1), longest * rng.random() ** 3)
            if rng.random() < 0.3 and received and received[-1] > start:
                end = min(received[-1], start + longest)  # the last receipt is then excluded
            for origin in ("device_live", "device_synthetic", "simulated"):
                got = subject.trend(p.rec.device_id, start, end, bucket, origin)
                wanted = expected_trend(boots, p.rec.device_id, start, end, bucket, origin=origin)
                assert got == wanted, (start, end, bucket, origin)
                counted += sum(b["windows"]["observed"] for b in got)
    return len(boots), counted


@pytest.mark.parametrize("seed", range(24))
def test_generated_histories_are_summarised_as_the_ledger_says(tmp_path, seed):
    rng = random.Random(f"analytics-{seed}")
    # near a leap day, the turn of a year and of a month
    start = rng.choice(
        (
            datetime(2028, 2, 28, 21, tzinfo=UTC),
            datetime(2026, 12, 31, 20, tzinfo=UTC),
            datetime(2026, 4, 30, tzinfo=UTC),
        )
    )
    with recording(tmp_path) as store:
        players = [
            Player(store, "peer-live-1", "device_live", rng, start),
            Player(store, "peer-live-2", "device_live", rng, start),
            Player(store, "peer-other", "simulated", rng, start),
            Player(store, "peer-live-1", "device_synthetic", rng, start),  # one device, two origins, the same days
        ]
        assert players[0].rec.device_id == players[3].rec.device_id
        for _ in range(50):
            rng.choice(players).step()
        compare(store, players, rng)


def test_the_generated_histories_contain_what_they_are_meant_to_test(tmp_path):
    """The comparison above proves nothing about a case that never occurs in it."""
    seen: dict[str, int] = {}
    with recording(tmp_path) as store:
        rng = random.Random("coverage of the generator")
        p = Player(store, "peer-live", "device_live", rng, datetime(2026, 12, 31, 20, tzinfo=UTC))
        for _ in range(200):
            p.step()
        sessions, counted = compare(store, [p], rng, ranges=40)
        for b in p.boots.values():
            for e in b.summary()["episodes"]:
                seen[e[3]] = seen.get(e[3], 0) + 1
                seen["no lower bound"] = seen.get("no lower bound", 0) + (e[4]["earliest"] is None)
            seen["conflicts"] = seen.get("conflicts", 0) + b.conflicts
            seen["without a valid window"] = seen.get("without a valid window", 0) + (
                b.summary()["positive_fraction_of_valid"] is None
            )
    assert sessions > 5
    assert counted > 1000
    for name in ("none", "withheld_window", "not_ready", "data_gap", "session_end", "no lower bound", "conflicts"):
        assert seen[name] > 0, (name, seen)
    assert seen["without a valid window"] > 0


# --------------------------------------------------------------------------------------------- known shapes
@pytest.mark.parametrize("letters", ["", "P", "N", "W", "R", "x", "PNWR", "pn"])
def test_a_long_session_of_one_kind(tmp_path, letters):
    with recording(tmp_path) as store:
        rng = random.Random(letters)
        p = Player(store, "peer-live", "device_live", rng, datetime(2028, 2, 28, 22, tzinfo=UTC))
        if letters:
            for _ in range(4):
                p.windows(350, letters if letters != "x" else "N", 1.0 if letters == "x" else 0.0)
        compare(store, [p], rng)


def smoothed(rng: random.Random, n: int, loss: float = 0.0) -> str:
    """What a device reports that smooths 4 of 5 decisions, where a window without a decision enters as a negative one:
    spells of agreeing decisions with some that disagree, contact lost now and then, windows that are never received.
    Written for this test from the description of the smoother."""
    letters, last, spell, on = [], [0] * 5, 0, False
    for _ in range(n):
        if spell == 0:
            spell, on = rng.randint(3, 60), rng.random() < 0.5
        spell -= 1
        state = rng.choices("vWR", (0.94, 0.05, 0.01))[0]
        decision = int(state == "v" and rng.random() < (0.85 if on else 0.1))
        last = [*last[1:], decision]
        positive = state == "v" and sum(last) >= 4
        letter = state if state != "v" else {(1, 1): "P", (0, 1): "n", (1, 0): "p", (0, 0): "N"}[decision, positive]
        letters.append("x" if rng.random() < loss else letter)
    return "".join(letters)


@pytest.mark.parametrize(
    "letters",
    ["Px" * 501, "PN" * 100, "PNN" * 90, "PWPRPxPN" * 40, "x" * 40 + "P" + "x" * 900 + "P", "PPxPPxxPW" * 40],
    ids=["isolated", "alternating", "one in three", "every end", "sparse", "pairs"],
)
def test_a_fragmented_session_is_summarised_whole(tmp_path, letters):
    with recording(tmp_path) as store:
        p = Player(store, "peer-live", "device_live", random.Random(3), datetime(2028, 2, 28, 22, tzinfo=UTC))
        p.exactly(letters)
        compare(store, [p], random.Random(4))
        runs = [run for run in re.split("[^P]+", letters) if run]
        assert len(Subject(store).summary(p.sid)["episodes"]) == len(runs)


@pytest.mark.parametrize("loss", [0.0, 0.02, 0.4])
def test_a_history_as_the_device_smooths_it_is_summarised_as_the_ledger_says(tmp_path, loss):
    with recording(tmp_path) as store:
        rng = random.Random(f"smoothed-{loss}")
        p = Player(store, "peer-live", "device_live", rng, datetime(2028, 2, 28, 22, tzinfo=UTC))
        for _ in range(3):
            p.exactly(smoothed(rng, 250, loss))
            p.reconnect()
        compare(store, [p], rng)
        assert len(Subject(store).summary(p.sid)["episodes"]) > 8


@pytest.mark.parametrize("bucket", ["hour", "day"])
def test_the_most_buckets_a_request_may_have_agree_too(tmp_path, bucket):
    with recording(tmp_path) as store:
        rng = random.Random(bucket)
        start = datetime(2028, 2, 27, 22, 10, tzinfo=UTC)
        p = Player(store, "peer-live", "device_live", rng, start)
        q = Player(store, "peer-live", "device_synthetic", rng, start)
        for _ in range(20):
            for x in (p, q):
                x.windows(8, "PNpnWR", 0.1)
                x.rec.later(hours=rng.choice((3, 13)) * (24 if bucket == "day" else 1))
        end = start + (timedelta(hours=365) if bucket == "hour" else timedelta(days=365))
        boots = [b for x in (p, q) for b in x.boots.values()]
        for origin in ("device_live", "device_synthetic"):
            got = Subject(store).trend(p.rec.device_id, start, end, bucket, origin)
            assert len(got) == 366
            assert got == expected_trend(boots, p.rec.device_id, start, end, bucket, origin=origin)
            assert sum(b["windows"]["observed"] for b in got) > 80


def test_the_order_of_arrival_changes_no_count(tmp_path):
    """The same windows, delivered in another order within one connection, give the same summary (their times aside)."""
    letters = random.Random(5).choices("PPPNpnWR", k=120)
    got = []
    for name, order in (
        ("in-order", list(range(120))),
        ("reversed", list(reversed(range(120)))),
        ("shuffled", random.Random(9).sample(range(120), 120)),
    ):
        with recording(tmp_path / name) as store:
            p = Player(store, "peer-live", "device_live", random.Random(1), datetime(2026, 12, 1, 12, tzinfo=UTC))
            p.rec.h.now_ms += 130 * STEP_MS
            out = GateResult()
            for seq in order:
                p._send(out, seq, letters[seq], 8 if letters[seq] in "WR" else 0, (seq + 1) * STEP_MS)
            p.rec.commit(out)
            subject = Subject(store)
            body = subject.summary(p.sid)
            assert body == p.boot.summary()
            body["episodes"] = [e[:4] for e in body["episodes"]]
            day = subject.trend(
                p.rec.device_id, datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC), "day"
            )
            got.append((body, day))
    assert got[0] == got[1] == got[2]


def test_buckets_of_any_size_add_up_to_the_session(tmp_path):
    with recording(tmp_path) as store:
        rng = random.Random(11)
        start = datetime(2028, 2, 27, 1, 30, tzinfo=UTC)
        p = Player(store, "peer-live", "device_live", rng, start)
        for _ in range(12):
            p.windows(300, "PPNpnWR", 0.1)
            p.rec.later(hours=5)
        subject = Subject(store)
        whole = subject.summary(p.sid)
        end = start + timedelta(days=5)
        for bucket in ("hour", "day"):
            got = subject.trend(p.rec.device_id, start, end, bucket)
            for key in ("observed", "valid", "withheld", "not_ready"):
                assert sum(b["windows"][key] for b in got) == whole["windows"][key]
            assert sum(b["positive_smoothed_windows"] for b in got) == whole["positive_smoothed_windows"]
        # a range divided anywhere counts the same windows
        cut = start + timedelta(hours=31, microseconds=7)
        parts = [subject.trend(p.rec.device_id, a, b, "hour") for a, b in ((start, cut), (cut, end))]
        assert sum(b["windows"]["observed"] for part in parts for b in part) == whole["windows"]["observed"]
