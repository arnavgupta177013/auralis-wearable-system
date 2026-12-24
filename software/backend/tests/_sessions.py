"""Helpers for the session history tests: recordings written through the real gate and store, and short-hands for
the session operations over HTTP.

Everything is synthetic. A ``Recorder`` drives the session gate with golden protocol vectors whose sequence numbers
and device times are patched, and commits the result as ingestion does. Its data origin is a property of the
simulated link (transport kind and SYNTHETIC flag), so ``device_live`` here labels synthetic bytes in a temporary
encrypted store: it exercises origin isolation, it is not device data.
"""

from __future__ import annotations

import itertools
import struct
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from auralis_ble import protocol as P
from fastapi.testclient import TestClient

import _wire as W
from _devices import PROTECTOR, device_client, headers, on_loop
from _harness import Clock, Harness
from _store import batch, make_store
from _synthetic import event_button_body
from auralis_backend.ble.compatibility import CompatibilityPolicy, TransportKind
from auralis_backend.ble.gate import DeviceLink, GateResult
from auralis_backend.ble.mapping import to_device_info
from auralis_backend.domain.common import DataOrigin
from auralis_backend.persistence.batches import ConnectionEvent, IngestEnvelope
from auralis_backend.persistence.store import TelemetryStore, new_id

API = "/api/v1/sessions"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
STEP_MS = 5000
CHILDREN = ("inferences", "device-status", "events", "gaps", "annotations")
NOTE: dict[str, Any] = {"occurred_at": None, "category": "note", "text": "Walked to the station"}

_LINKS = {
    "device_live": (TransportKind.PHYSICAL_BLE, 0),
    "device_synthetic": (TransportKind.PHYSICAL_BLE, P.F_SYNTHETIC),
    "simulated": (TransportKind.SIMULATED, P.F_SYNTHETIC),
}
_boot_ids = itertools.count(0xB0071D01)


def store_dir(tmp_path: Path) -> Path:
    return tmp_path / "store"


class Recorder:
    """One device whose records are committed as they are produced."""

    def __init__(
        self,
        store: TelemetryStore,
        peer: str = "peer-synthetic-01",
        *,
        origin: str = "simulated",
        start: datetime = T0,
        write: Callable[[Any], Any] | None = None,
    ) -> None:
        kind, self.flags = _LINKS[origin]
        self.origin = DataOrigin(origin)
        self.store = store
        self._write = write or store.write_batch
        self.ref = store.ensure_device(kind, peer).ref
        self.clock = Clock(start)
        policy = CompatibilityPolicy(allow_synthetic_device_data=True) if origin == "device_synthetic" else None
        self.h = Harness(DeviceLink(peer, transport=kind, policy=policy, utc_now=self.clock, id_factory=new_id))
        self.info = W.Info()
        self.seq = self.event_seq = self.ble_session = 0

    @property
    def device_id(self) -> str:
        return self.ref.device_id

    @property
    def session_id(self) -> str:
        """The device's most recently created session."""
        with self.store.reader().snapshot() as conn:
            value: str = conn.exec_driver_sql(
                "SELECT session_id FROM recording_sessions WHERE device_pk = ? ORDER BY id DESC LIMIT 1",
                (self.ref.device_pk,),
            ).scalar_one()
            return value

    def commit(self, r: GateResult, *events: ConnectionEvent) -> Any:
        ident, report = self.h.link.assessed_identity(), self.h.link.compatibility
        info = to_device_info(ident) if ident is not None and report and report.verdict == "compatible" else None
        gaps = tuple((new_id("gap"), g) for g in r.gaps)
        return self._write(
            batch(
                IngestEnvelope(
                    self.ref, self.origin, tuple(r.admitted), gaps, events, self.h.link.boot_snapshot(), info, 60
                )
            )
        )

    # ------------------------------------------------------------------------------------- device actions
    def connect(self, **session: Any) -> Recorder:
        """Connect and start a BLE session of the current boot."""
        r = self.h.connect()
        assert self.h.link.conn is not None
        cid = self.h.link.conn.connection_id
        r.extend(self.h.read_info(self.info, flags=self.flags))
        self.ble_session += 1
        body = W.session_start_body(
            **{
                "session_id": self.ble_session,
                "first_session": self.ble_session == 1,
                "next_event_seq": self.event_seq,
                "next_inference_seq": self.seq,
                "disconnected_ms": None if self.ble_session == 1 else 0,
                **session,
            }
        )
        r.extend(self.h.send(P.T_SESSION_START, body, flags=self.flags))
        now = self.clock.now
        self.commit(
            r,
            ConnectionEvent("opened", cid, now),
            ConnectionEvent("assessed", cid, now, self.h.link.compatibility),
        )
        assert r.admitted, r.rejections
        return self

    def boot(self, **session: Any) -> Recorder:
        """A new boot (its identifier is unique in the process) and its first connection."""
        if self.h.link.conn is not None:
            self.disconnect()
        self.info = self.info.with_(boot_id=next(_boot_ids))
        self.seq = self.event_seq = self.ble_session = 0
        self.h.now_ms = 1000
        return self.connect(**session)

    def disconnect(self) -> Recorder:
        assert self.h.link.conn is not None
        cid = self.h.link.conn.connection_id
        self.commit(self.h.link.disconnected("link_lost"), ConnectionEvent("closed", cid, self.clock.now, cause="lost"))
        return self

    def later(self, **delta: float) -> Recorder:
        self.clock.now += timedelta(**delta)
        return self

    def _window(self, state: str) -> bytes:
        if state == "valid":
            return W.inference_body(seq=self.seq, window_end_ms=self.h.now_ms % 2**32)
        return W.withheld_body(seq=self.seq, window_end_ms=self.h.now_ms % 2**32, not_ready=state == "not_ready")

    def windows(self, n: int = 1, state: str = "valid") -> Recorder:
        r = GateResult()
        for _ in range(n):
            self.h.now_ms += STEP_MS
            r.extend(self.send(P.T_INFERENCE, self._window(state)))
            self.seq += 1
        assert len(r.admitted) == n, r.rejections
        self.commit(r)
        return self

    def lose(self, n: int) -> Recorder:
        """The device produces ``n`` windows the gateway never receives."""
        self.h.now_ms += n * STEP_MS
        self.seq += n
        return self

    def send(self, type_: int, body: bytes, *, t_ms: int | None = None) -> GateResult:
        return self.h.send(type_, body, flags=self.flags, t_ms=t_ms)

    def status(self, n: int = 1, *, name: str = "status_battery_not_fitted") -> Recorder:
        r = GateResult()
        for _ in range(n):
            self.h.now_ms += 1
            r.extend(self.send(P.T_DEVICE_STATUS, W.status_body(name)))
        assert len(r.admitted) == n, r.rejections
        self.commit(r)
        return self

    def event(self, name: str = "event_button_press", n: int = 1) -> Recorder:
        r = GateResult()
        for _ in range(n):
            self.h.now_ms += 1
            body = bytearray(
                event_button_body(self.event_seq, self.h.now_ms % 2**32)
                if name == "event_button_press"
                else W.golden_body(name)
            )
            struct.pack_into("<I", body, 0, self.event_seq)
            r.extend(self.send(P.T_EVENT, bytes(body)))
            self.event_seq += 1
        assert len(r.admitted) == n, r.rejections
        self.commit(r)
        return self


@contextmanager
def recording(tmp_path: Path) -> Iterator[TelemetryStore]:
    """The application's store, opened directly: what is recorded here is there when the application starts."""
    store = make_store(store_dir(tmp_path), PROTECTOR)
    try:
        yield store
    finally:
        store.close()


@contextmanager
def history_client(tmp_path: Path | None, transport: Any = None, **kw: Any) -> Iterator[TestClient]:
    with device_client(tmp_path, transport, **kw) as c:
        yield c


def live_recorder(c: TestClient, peer: str, **kw: Any) -> Recorder:
    """A recorder that commits through the running application's writer thread."""
    telemetry = c.app.state.runtime.telemetry  # type: ignore[attr-defined]

    def on_writer(fn: Callable[..., Any], *args: Any) -> Any:
        return on_loop(c, telemetry.ingestion.call_writer, fn, *args)

    rec: Recorder = on_writer(lambda: Recorder(telemetry.store, peer, **kw))
    rec._write = lambda b: on_writer(telemetry.store.write_batch, b)
    return rec


def service(c: TestClient) -> Any:
    return c.app.state.runtime.sessions  # type: ignore[attr-defined]


def get(c: TestClient, s: dict[str, Any], path: str = "", **params: Any) -> Any:
    return c.get(API + path, params=params, headers=headers(s))


def annotate(c: TestClient, s: dict[str, Any], session_id: str, key: str | None = None, /, **body: Any) -> Any:
    return c.post(f"{API}/{session_id}/annotations", json=NOTE | body, headers=headers(s, key))


def pages(c: TestClient, s: dict[str, Any], path: str = "", **params: Any) -> list[list[dict[str, Any]]]:
    """Every page of a traversal, checking the page information of each."""
    out: list[list[dict[str, Any]]] = []
    cursor = None
    while True:
        r = get(c, s, path, **params, **({} if cursor is None else {"cursor": cursor}))
        assert r.status_code == 200, r.text
        page = r.json()["page"]
        assert not out or r.json()["items"][:1] != out[-1][-1:], "a page repeats the end of the previous one"
        out.append(r.json()["items"])
        assert page["has_more"] == (page["next_cursor"] is not None)
        cursor = page["next_cursor"]
        if cursor is None:
            return out


def walk(c: TestClient, s: dict[str, Any], path: str = "", **params: Any) -> list[dict[str, Any]]:
    return [item for page in pages(c, s, path, **params) for item in page]


def refusal(r: Any) -> tuple[int, str]:
    return r.status_code, r.json()["error"]["code"]
