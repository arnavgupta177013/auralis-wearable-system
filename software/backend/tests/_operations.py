"""The served operations as data: for each of them a request that succeeds, the query parameters it declares, and a
fingerprint of everything a request could change. Shared by the query validation tests.

Everything is synthetic: a simulated transport, golden protocol vectors and an encrypted temporary store.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi.testclient import TestClient

from _auth import BROWSER, request_code
from _devices import KEY, AdvertisingTransport, bearer, enrol, scan
from _sessions import NOTE, Recorder, history_client, recording
from auralis_backend.auth.policy import OPERATION_POLICIES, OperationPolicy, RateClass
from auralis_backend.auth.ratelimit import Limit, RateLimiter

PREFIX = "/api/v1"
SERVED: dict[str, OperationPolicy] = {o: p for o, p in OPERATION_POLICIES.items() if p.status == "implemented"}
BROWSER_OPERATIONS = ("request_enrolment_code", "enrol_client", "refresh_session", "end_session")

_PAGE = {"cursor": "A" * 24, "limit": "5"}
#: Operation -> its declared query parameters, each with a value that passes validation. Written out, not derived: it is
#: the published contract the application is compared with. An operation that is not named here declares none.
QUERY: dict[str, dict[str, str]] = {
    "list_devices": _PAGE,
    "list_sessions": {
        "device_id": "dev_" + "0" * 24,
        "started_after": "2026-12-01T00:00:00Z",
        "started_before": "2026-12-02T00:00:00Z",
        "origin": "simulated",
        **_PAGE,
    },
    "list_session_inferences": {"state": "valid", **_PAGE},
    "list_session_status": _PAGE,
    "list_session_events": {"kind": "button", **_PAGE},
    "list_session_gaps": _PAGE,
    "list_session_annotations": _PAGE,
    "get_trends": {
        "device_id": "dev_" + "0" * 24,
        "from": "2026-12-01T00:00:00Z",
        "to": "2026-12-02T00:00:00Z",
        "bucket": "hour",
        "origin": "simulated",
    },
}
#: The declared parameters without which an operation cannot succeed.
REQUIRED: dict[str, tuple[str, ...]] = {"get_trends": ("device_id", "from", "to")}


@dataclasses.dataclass(frozen=True)
class Call:
    method: str
    path: str
    headers: dict[str, str]
    json: Any = None
    #: Required query parameters, sent with every query that does not name them itself.
    required: dict[str, str] = dataclasses.field(default_factory=dict)


class World:
    """A running application in which every served operation has something to act on."""

    def __init__(self, client: TestClient, transport: AdvertisingTransport, device_id: str, session_id: str) -> None:
        self.c, self.transport, self.device_id, self.session_id = client, transport, device_id, session_id
        self.runtime = client.app.state.runtime  # type: ignore[attr-defined]
        auth = self.runtime.auth
        auth.limiter = RateLimiter(auth._mono, dict.fromkeys(RateClass, Limit(1e6, 1e6)))
        self.other_client = enrol(client, "Other browser")["client_id"]
        self.session = enrol(client, scopes=["read", "write", "admin"])  # its cookie is the one in the jar
        self.candidate = next(
            x["candidate_id"] for x in scan(client, self.session) if x["already_registered_device_id"] is None
        )

    def call(self, operation: str) -> Call:
        """A request without a query that succeeds, once."""
        policy = SERVED[operation]
        path = PREFIX + policy.path.format(
            device_id=self.device_id, session_id=self.session_id, client_id=self.other_client, purpose="export"
        )
        body: Any = {
            "request_enrolment_code": lambda: {"label": "New browser"},
            "enrol_client": lambda: {"code": self._code()},
            "start_scan": lambda: {"duration_s": 1},
            "register_device": lambda: {"candidate_id": self.candidate},
            "update_device": lambda: {"display_name": "Left wrist"},
            "create_session_annotation": lambda: NOTE,
            "replace_retention": lambda: {"records_days": 3650, "logs_days": 30},
            "grant_consent": lambda: {"purpose": "export", "policy_version": "export-1"},
            "select_usb_port": lambda: {"port": None},
        }.get(operation, lambda: None)()
        headers = dict(BROWSER) if operation in BROWSER_OPERATIONS else bearer(self.session)
        if operation in ("register_device", "revoke_device", "create_session_annotation"):
            headers["Idempotency-Key"] = KEY
        required = {name: QUERY[operation][name] for name in REQUIRED.get(operation, ())}
        return Call(policy.method, path, headers, body, required)

    def _code(self) -> str:
        assert request_code(self.c, "Third browser").status_code == 202
        code: str = self.c.app.state.console.last_code()  # type: ignore[attr-defined]
        return code

    def send(self, call: Call, query: str | None = None) -> Any:
        named = {name for name, _ in parse_qsl(query or "", keep_blank_values=True)}
        if missing := {name: value for name, value in call.required.items() if name not in named}:
            query = "&".join(filter(None, (query, urlencode(missing))))
        url = call.path if query is None else f"{call.path}?{query}"
        return self.c.request(call.method, url, headers=call.headers, json=call.json)

    def state(self) -> dict[str, Any]:
        """Everything an operation could have changed: every stored row, the volatile credentials, the console, the
        transport, the discovery, the gateway's workers and what the services counted. The rate limiter is not
        part of it: a refused request may spend a token."""
        r = self.runtime
        with r.telemetry.store.reader().snapshot() as conn:
            tables = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY 1").scalars()
            rows = {
                t: sorted(map(repr, conn.exec_driver_sql(f'SELECT * FROM "{t}"').all()))  # noqa: S608 - our schema
                for t in tables.all()
            }
        scan_state = r.devices.discovery.snapshot()
        return rows | {
            "credentials": {k: n for k, n in r.auth.outstanding().items() if k != "rate_buckets"},
            "cookie": self.c.cookies.get("auralis_refresh", path="/api/v1/auth/session"),
            "console": len(self.c.app.state.console.messages),  # type: ignore[attr-defined]
            "transport": (self.transport.scans, self.transport.connects),
            "discovery": (scan_state.scanning, [x.candidate_id for x in scan_state.candidates]),
            "workers": sorted(r.devices.gateway.workers),
            "counted": (r.devices.counters.snapshot(), r.sessions.counters.snapshot(), r.analytics.counters.snapshot()),
            "privacy": r.privacy.counters.snapshot(),
        }


@contextmanager
def world(tmp_path: Path, prepare: Callable[[World], None] | None = None) -> Iterator[World]:
    with recording(tmp_path) as store:
        rec = Recorder(store, "syn-1")
        rec.boot().windows(2).lose(2).windows(1).status(1).event().disconnect()
        device_id, session_id = rec.device_id, rec.session_id
    transport = AdvertisingTransport()
    transport.add("syn-1")
    transport.add("syn-2")
    with history_client(tmp_path, transport, consents=("local_storage", "analytics")) as c:
        w = World(c, transport, device_id, session_id)
        if prepare is not None:
            prepare(w)
        yield w
