"""Helpers for the session analytics and trend tests: recordings described by a pattern, and applications whose
synthetic user has consented to analytics.

A pattern has one letter per device window: ``P`` valid with a positive smoothed alert, ``N`` valid with a negative
one, ``W`` withheld, ``R`` not ready, ``x`` produced by the device but never received. ``w`` is a withheld window with
two reasons; ``p`` and ``n`` are valid windows whose own decision (positive, negative) differs from the smoothed one.
Everything is synthetic: golden protocol vectors with patched fields, in encrypted temporary stores.

``analytics_client`` records the consent in the store, as ``grant_consent`` does. ``Consent`` is an authority for the
tests of the service without an application: ``create_app`` accepts none.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auralis_ble import protocol as P
from fastapi.testclient import TestClient

import _wire as W
from _devices import headers
from _sessions import STEP_MS, Recorder, history_client
from auralis_backend.ble.gate import GateResult
from auralis_backend.persistence.store import TelemetryStore

ANALYTICS = "/api/v1/sessions/{}/analytics"
TRENDS = "/api/v1/analytics/trends"
#: Byte offsets in the INFERENCE body (decode_inference).
_REASONS, _WINDOW_ALERT, _SMOOTHED = 20, 50, 51
PPG_CONTACT, EDA_FLAT, NOT_CALIBRATED = 1 << 3, 1 << 12, 1 << 0
_REASONS_OF = {"W": PPG_CONTACT, "w": PPG_CONTACT | EDA_FLAT, "R": NOT_CALIBRATED}
#: The decision of the window alone, and the smoothed one.
_ALERTS_OF = {"P": (1, 1), "N": (0, 0), "p": (1, 0), "n": (0, 1)}
CALIBRATION_OUTCOMES = {name: code for code, name in enumerate(P.CAL_OUTCOME)}
CALIBRATION_KIND = P.EVENT_NAMES.index("calibration")


class Consent:
    """An authority whose answer the test sets. ``asked`` counts the questions."""

    def __init__(self, status: Any = "granted") -> None:
        self.value, self.asked = status, 0

    def grant(self) -> int | None:
        self.asked += 1
        if isinstance(self.value, Exception):
            raise self.value
        return 1 if self.value == "granted" else None


def window_body(letter: str, seq: int, end_ms: int, reasons: int | None = None) -> bytes:
    if letter in _ALERTS_OF:
        b = bytearray(W.inference_body(seq=seq, window_end_ms=end_ms))
        b[_WINDOW_ALERT], b[_SMOOTHED] = _ALERTS_OF[letter]
    else:
        b = bytearray(W.withheld_body(seq=seq, window_end_ms=end_ms, not_ready=letter == "R"))
        struct.pack_into("<I", b, _REASONS, _REASONS_OF[letter] if reasons is None else reasons)
    return bytes(b)


def play(rec: Recorder, pattern: str, *, step_s: float = 0.0) -> Recorder:
    """The device produces the windows of ``pattern``. ``step_s`` advances the gateway clock before each of them."""
    r, sent = GateResult(), 0
    for letter in pattern:
        rec.later(seconds=step_s)
        rec.h.now_ms += STEP_MS
        if letter != "x":
            r.extend(rec.send(P.T_INFERENCE, window_body(letter, rec.seq, rec.h.now_ms % 2**32)))
            sent += 1
        rec.seq += 1
    assert len(r.admitted) == sent, r.rejections
    rec.commit(r)
    return rec


def redeliver(rec: Recorder, seq: int, letter: str, end_ms: int | None = None) -> Any:
    """Send a window with a sequence number that was already used (other content: a conflict)."""
    end = rec.h.now_ms if end_ms is None else end_ms
    return rec.commit(rec.send(P.T_INFERENCE, window_body(letter, seq, end % 2**32)))


def calibration(rec: Recorder, outcome: str) -> Recorder:
    rec.h.now_ms += 1
    body = W.event_body(
        seq=rec.event_seq, kind=CALIBRATION_KIND, a=CALIBRATION_OUTCOMES[outcome], t_ms=rec.h.now_ms % 2**32
    )
    r = rec.send(P.T_EVENT, body)
    assert len(r.admitted) == 1, r.rejections
    rec.event_seq += 1
    rec.commit(r)
    return rec


#: Two windows not ready, episodes of 3, 2 and 2 positive windows, two withheld windows, one that is never received.
#: The first three windows are received before 10:00 UTC, the others after it.
GUIDE_PATTERN = "RRNNPPPNNPPWwNNPPxNN"
#: The simulated device: an episode ended by a window that is not ready, and one whose end was observed.
SIMULATED_PATTERN = "NPPRNPPN"


def guide_history(store: TelemetryStore) -> dict[str, str]:
    """The history behind the examples of the frontend guide and the demonstration."""
    start = datetime(2026, 12, 1, 9, 59, 40, tzinfo=UTC)
    d = Recorder(store, "demo-1", origin="device_live", start=start)
    calibration(play(d.boot(), GUIDE_PATTERN, step_s=5), "accepted")
    redeliver(d, 3, "P")  # another content under a number that was used: kept, flagged and not counted
    d.disconnect()
    first = d.session_id
    d.clock.now = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
    play(d.boot(), "WWWW", step_s=5).disconnect()
    d.clock.now = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    play(d.boot(), "NNPP", step_s=5).disconnect()
    last = d.session_id
    other = play(Recorder(store, "demo-2", start=start).boot(), SIMULATED_PATTERN, step_s=5).disconnect()
    simulated = {"simulated": other.device_id, "simulated_session": other.session_id}
    return {"device": d.device_id, "session": first, "last": last} | simulated


@contextmanager
def analytics_client(tmp_path: Path | None, **kw: Any) -> Iterator[TestClient]:
    """An application whose synthetic user has consented to local storage and analytics (``decide`` changes that)."""
    with history_client(tmp_path, **{"consents": ("local_storage", "analytics"), **kw}) as c:
        yield c


def summary(c: TestClient, s: dict[str, Any], session_id: str, **params: Any) -> Any:
    return c.get(ANALYTICS.format(session_id), params=params, headers=headers(s))


def trends(c: TestClient, s: dict[str, Any], device_id: str, start: str, end: str, **params: Any) -> Any:
    query = {"device_id": device_id, "from": start, "to": end, **params}
    return c.get(TRENDS, params=query, headers=headers(s))
