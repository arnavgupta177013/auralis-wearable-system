"""Unit tests of the device management building blocks: discovery, page cursors, the freshness rule, the battery and
capability views, display names, the feature matrix, the device repository and the 0003 schema revision.

All inputs are synthetic (golden protocol vectors, scripted peers, temporary encrypted stores).
"""

from __future__ import annotations

import asyncio
import functools
import typing
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from auralis_ble import protocol as P
from pydantic import ValidationError
from sqlalchemy import select, text

import _wire as W
from _auth import Clocks
from _devices import AdvertisingTransport
from _store import FakeProtector, make_store, undo_session_history
from auralis_backend.ble.compatibility import CAPABILITY_CLASSES, HardwareLine, TransportKind
from auralis_backend.ble.mapping import device_status_from_serial
from auralis_backend.contracts.device_models import DeviceRegistration, DeviceUpdate, normalise_display_name
from auralis_backend.devices import cursor as C
from auralis_backend.devices.discovery import (
    CANDIDATE_LIMIT,
    CANDIDATE_TTL_S,
    DiscoveryService,
    DiscoveryUnavailableError,
    ScanInProgressError,
)
from auralis_backend.devices.features import DeploymentFacts, feature_matrix
from auralis_backend.devices.live import freshness, inference_limit_s, status_limit_s
from auralis_backend.devices.service import (
    DeviceService,
    RegistryUnavailableError,
    battery_mv,
    capability_view,
)
from auralis_backend.domain.common import Freshness
from auralis_backend.domain.identity import DeviceInfo
from auralis_backend.domain.sessions import CompatibilityReport, ConnectionState
from auralis_backend.gateway.transport import DiscoveredPeer, TransportError
from auralis_backend.persistence import migrate
from auralis_backend.persistence.devices import (
    MAX_REGISTERED_DEVICES,
    DeviceAlreadyRegisteredError,
    DeviceRepository,
    DeviceRow,
    IdempotencyCollisionError,
    IdempotencyWrite,
    RegistryFullError,
    SortKey,
    _origins,
)
from auralis_backend.persistence.schema import SCHEMA_REVISION, devices, storage_events
from auralis_backend.services.idempotency import ScopedLocks, key_digest, request_digest

PROTECTOR = FakeProtector()
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
#: DEVICE_INFO of a synthetic wearable on the as-built P4 board (firmware 0.7.0, protocol 1.3).
P4_INFO: dict[str, Any] = {
    "protocol_major": 1,
    "protocol_minor": 3,
    "build": "normal",
    "security_level": "lesc_just_works_bonded",
    "capabilities": [
        "inference",
        "device_status",
        "hardware_status",
        "events",
        "comm_diag",
        "cmd_query",
        "skin_temperature_uncalibrated",
        "motion_diagnostic",
        "event_button",
        "le_secure_connections",
        "bonding_window",
    ],
    "capabilities_raw": 52031,
    "max_message": 320,
    "max_fragments": 20,
    "source_digest32": "2dc81df1",
    "model_digest": "f52d357a",
    "boot_id": "b0071d01",
    "reset_reason": "power_on",
    "board": "xiao_esp32c3_p4_as_built",
    "hw_revision": "perfboard_p4_as_built",
    "window_s": 30,
    "step_s": 5,
    "status_period_s": 10,
    "diag_period_s": 30,
    "calibration_duration_s": 300,
    "fw_name": "auralis_model_d",
    "fw_version": "0.7.0",
    "model_config": "D",
    "feature_spec": "stepc-1",
    "pin_profile": "perfboard_p4_as_built_wiring_confirmed",
    "synthetic_flag": True,
    "diagnostic_flag": False,
}


def report(line: str | None) -> CompatibilityReport:
    return CompatibilityReport.model_validate(
        {
            "verdict": "compatible",
            "negotiated": False,
            "findings": [],
            "hardware_line": line,
            "data_origin": "simulated",
            "physical_verification": "not_verified",
            "boot_transition": "first_connection",
            "assessed_at": "2026-12-01T12:00:00Z",
        }
    )


def status(name: str = "status_battery_not_fitted"):
    m = P.parse_message(bytes.fromhex(W.load_vectors()[name]["hex"]))
    return device_status_from_serial(P.to_device_status(m, P.decode(m), 0))


def with_power(s, **power: Any):
    """The status with its power block replaced (no validation: the function under test must not trust it)."""
    assert s.hardware is not None
    hw = s.hardware.model_copy(update={"power": s.hardware.power.model_copy(update=power)})
    return s.model_copy(update={"hardware": hw})


def sync(fn: Any) -> Any:
    """Run an async test on a fresh event loop (the suite uses no asyncio plugin)."""

    @functools.wraps(fn)
    def wrapper(*a: Any, **k: Any) -> Any:
        return asyncio.run(fn(*a, **k))

    return wrapper


# ------------------------------------------------------------------------------------------------- discovery
class Spawner:
    def __init__(self) -> None:
        self.tasks: list[asyncio.Task[None]] = []

    def __call__(self, name: str, coro) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self.tasks.append(task)
        return task

    async def settle(self) -> None:
        await asyncio.gather(*self.tasks, return_exceptions=True)


@sync
async def test_candidates_expire_after_the_scan_by_the_monotonic_clock():
    clocks = Clocks()
    t = AdvertisingTransport()
    t.add("a")
    d = DiscoveryService(t, monotonic=clocks.monotonic, utc_now=clocks.now)
    spawn = Spawner()
    d.start(1, spawn)
    await spawn.settle()
    (cand,) = d.snapshot().candidates
    clocks.advance(CANDIDATE_TTL_S - 1)
    assert d.resolve(cand.candidate_id) is not None
    clocks.utc -= timedelta(days=1)  # a wall-clock step does not extend or end validity
    clocks.advance(1)
    assert d.resolve(cand.candidate_id) is None
    assert d.snapshot().candidates == ()
    assert d.counters.get("candidates_expired") == 1


@sync
async def test_discovery_bounds_and_filters_what_it_lists():
    t = AdvertisingTransport()
    for i in range(CANDIDATE_LIMIT + 5):
        t.add(f"peer-{i:02d}")
    t.others = [
        DiscoveredPeer("", P.DEVICE_NAME, -40),  # malformed reference
        DiscoveredPeer("x" * 300, P.DEVICE_NAME, -40),  # oversized reference
        DiscoveredPeer("peer-00", P.DEVICE_NAME, 99),  # repeat with an implausible RSSI: kept, RSSI unchanged
        DiscoveredPeer("other", "AURALIS-SYN", -10),  # not the advertised name
    ]
    d = DiscoveryService(t)
    spawn = Spawner()
    d.start(1, spawn)
    await spawn.settle()
    snap = d.snapshot()
    assert len(snap.candidates) == CANDIDATE_LIMIT
    assert len({c.candidate_id for c in snap.candidates}) == CANDIDATE_LIMIT
    assert all(c.rssi_dbm is None or -127 <= c.rssi_dbm <= 20 for c in snap.candidates)
    assert snap.candidates[0].rssi_dbm == -50
    assert (d.counters.get("candidates_dropped"), d.counters.get("candidates_malformed")) == (5, 2)
    assert d.counters.get("candidates_unsupported") == 1


@sync
async def test_a_scan_that_hangs_is_bounded_and_stop_cancels_it():
    t = AdvertisingTransport()
    t.add("a")
    t.scan_delay_s = 60
    d = DiscoveryService(t)
    spawn = Spawner()
    d.start(1, spawn)
    with pytest.raises(ScanInProgressError):
        d.start(1, spawn)
    assert await d.stop(1.0) is True
    assert d.scanning is False
    assert d.snapshot().candidates == ()
    with pytest.raises(DiscoveryUnavailableError, match="stopping"):
        d.start(1, spawn)


@sync
async def test_a_scan_past_its_grace_fails_without_candidates(monkeypatch):
    from auralis_backend.devices import discovery as D  # noqa: PLC0415

    monkeypatch.setattr(D, "SCAN_GRACE_S", 0.05)
    t = AdvertisingTransport()
    t.add("a")

    async def hangs(timeout_s: float) -> list[DiscoveredPeer]:
        await asyncio.sleep(5)
        return []

    monkeypatch.setattr(t, "discover", hangs)
    d = DiscoveryService(t)
    spawn = Spawner()
    d.start(1, spawn)
    await spawn.settle()
    assert d.counters.get("scans_failed") == 1
    assert d.snapshot().candidates == ()
    assert d.scanning is False
    assert d.adapter == "available"


@sync
async def test_a_spawn_refusal_leaves_no_scan_running():
    t = AdvertisingTransport()
    d = DiscoveryService(t)

    def busy(name: str, coro) -> asyncio.Task[None]:
        coro.close()
        raise ValueError("a task named 'device-discovery-scan' is already running")

    def closed(name: str, coro) -> asyncio.Task[None]:
        coro.close()
        raise RuntimeError("supervisor is shut down")

    with pytest.raises(ScanInProgressError):
        d.start(1, busy)
    with pytest.raises(DiscoveryUnavailableError, match="scan_not_started"):
        d.start(1, closed)
    assert d.scanning is False
    assert d.scan_ends_at is None


@sync
async def test_a_transport_error_marks_the_adapter():
    t = AdvertisingTransport()
    t.scan_error = TransportError("permission_denied", "synthetic")
    d = DiscoveryService(t)
    spawn = Spawner()
    d.start(1, spawn)
    await spawn.settle()
    assert d.adapter == "permission_denied"
    t.scan_error = None
    t.add("a")
    d.start(1, spawn)
    await spawn.settle()
    assert d.adapter == "available"
    assert len(d.snapshot().candidates) == 1


def test_discovery_without_a_transport_refuses_scans():
    d = DiscoveryService(None)
    assert d.snapshot().adapter == "unavailable"
    with pytest.raises(DiscoveryUnavailableError, match="adapter_unavailable"):
        d.start(1, lambda n, c: c.close())  # type: ignore[arg-type,func-returns-value]


# ---------------------------------------------------------------------------------------------------- cursor
KEY = b"\x11" * 32
POS = SortKey("2026-11-30T10:00:00.000001Z", 7)


def test_cursors_round_trip_and_refuse_every_alteration():
    scope = C.scope_digest("cli_a", None)
    cur = C.encode(KEY, 3, POS, scope, NOW)
    assert 16 <= len(cur) <= 128
    assert C.decode(KEY, 3, cur, scope, NOW) == POS
    whole_second = SortKey("2026-11-30T10:00:00.000000Z", 2)
    assert C.decode(KEY, 3, C.encode(KEY, 3, whole_second, scope, NOW), scope, NOW) == whole_second
    cases = {
        "other key": (b"\x22" * 32, 3, cur, scope),
        "other client": (KEY, 3, cur, C.scope_digest("cli_b", None)),
        "other access": (KEY, 3, cur, C.scope_digest("cli_a", frozenset({"dev_x"}))),
        "truncated": (KEY, 3, cur[:-4], scope),
        "garbage": (KEY, 3, "!!!!" * 10, scope),
        "flipped": (KEY, 3, ("B" if cur[5] == "A" else "A").join((cur[:5], cur[6:])), scope),
    }
    for name, (key, epoch, value, sc) in cases.items():
        with pytest.raises(C.DeviceCursorError) as e:
            C.decode(key, epoch, value, sc, NOW)
        assert e.value.code == "cursor_invalid", name
    with pytest.raises(C.DeviceCursorError) as e:
        C.decode(KEY, 4, cur, scope, NOW)  # the store's cursor epoch changed (restore)
    assert e.value.code == "cursor_expired"
    with pytest.raises(C.DeviceCursorError) as e:
        C.decode(KEY, 3, cur, scope, NOW + C.CURSOR_LIFETIME)
    assert e.value.code == "cursor_expired"


def test_the_scope_digest_depends_on_the_device_set_not_its_order():
    assert C.scope_digest("c", frozenset({"a", "b"})) == C.scope_digest("c", frozenset({"b", "a"}))
    assert C.scope_digest("c", frozenset()) != C.scope_digest("c", None)


# ------------------------------------------------------------------------------------------------- freshness
@pytest.mark.parametrize(
    ("value_boot", "received", "limit", "now", "live", "has", "expected"),
    [
        (("b", 1), 100.0, 15.0, 110.0, ("b", 1), True, Freshness.CURRENT),
        (("b", 1), 100.0, 15.0, 115.0, ("b", 1), True, Freshness.CURRENT),
        (("b", 1), 100.0, 15.0, 115.001, ("b", 1), True, Freshness.STALE),
        (("b", 1), None, 15.0, 100.0, ("b", 1), True, Freshness.STALE),  # from an earlier run
        (("b", 1), 100.0, None, 100.0, ("b", 1), True, Freshness.STALE),  # no limit known
        (("b", 1), 100.0, 0.0, 100.0, ("b", 1), True, Freshness.STALE),  # zero period
        (("b", 1), 100.0, 15.0, 101.0, None, True, Freshness.STALE),  # not admitting
        (None, 100.0, 15.0, 101.0, None, True, Freshness.STALE),  # no boot known and not admitting
        (("b", 1), 100.0, 15.0, 101.0, ("b", 2), True, Freshness.STALE),  # same boot id, other generation
        (("a", 1), 100.0, 15.0, 101.0, ("b", 1), True, Freshness.STALE),  # another boot
        (None, None, 15.0, 101.0, ("b", 1), False, Freshness.UNAVAILABLE),
    ],
)
def test_the_freshness_rule(value_boot, received, limit, now, live, has, expected):  # noqa: PLR0917
    assert freshness(value_boot, received, limit, now, live, has_value=has) is expected


def test_freshness_limits_follow_the_device_periods():
    assert (inference_limit_s(5), status_limit_s(10)) == (15.0, 20.0)
    assert inference_limit_s(0) is None
    assert status_limit_s(0) is None


# --------------------------------------------------------------------------------------- battery, capabilities
def test_the_as_built_board_never_reports_a_battery_value():
    s = status()
    assert s.hardware is not None
    assert s.hardware.power.battery_state == "not_fitted"
    assert battery_mv(s, report("perfboard_p4_as_built")) is None
    # even a record claiming a measurement is not believed on a line without a divider
    claimed = with_power(s, battery_mv=3900, battery_state="ok", sensed=True)
    assert battery_mv(claimed, report("perfboard_p4_as_built")) is None
    # a line with sensing and a measured state reports the uncalibrated value; never zero for missing data
    assert battery_mv(claimed, report("devkit_breadboard_v0_3")) == 3900
    for state in ("not_fitted", "not_sensed", "unknown"):
        assert battery_mv(with_power(claimed, battery_state=state), report("devkit_breadboard_v0_3")) is None
    assert battery_mv(with_power(claimed, sensed=False), None) is None
    assert battery_mv(None, report(None)) is None


def test_capabilities_of_the_as_built_firmware():
    view = capability_view("dev_" + "a" * 24, DeviceInfo.model_validate(P4_INFO), NOW)
    assert view.negotiated is False
    assert view.refused == []
    assert view.declared == P4_INFO["capabilities"]
    assert view.supported_by_gateway["inference"] == "mandatory"
    assert "battery_voltage" not in view.supported_by_gateway
    assert "finger_eda" not in view.declared
    assert view.record_types == ["inference", "device_status", "event", "comm_diag", "cmd_response"]
    empty = capability_view("dev_" + "a" * 24, None, None)
    assert (empty.declared, empty.supported_by_gateway, empty.assessed_at) == ([], {}, None)


def test_a_battery_capability_is_never_supported_on_the_as_built_line():
    info = DeviceInfo.model_validate({**P4_INFO, "capabilities": [*P4_INFO["capabilities"], "battery_voltage"]})
    view = capability_view("dev_" + "a" * 24, info, NOW)
    assert "battery_voltage" in view.refused
    assert "battery_voltage" not in view.supported_by_gateway
    assert HardwareLine.PERFBOARD_P4_AS_BUILT.value == "perfboard_p4_as_built"


# ---------------------------------------------------------------------------------- names, digests, features
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Left wrist ", "Left wrist"),
        ("Cafe\u0301", "Caf\u00e9"),
        ("x" * 64, "x" * 64),
        ("\u00e9" * 64, "\u00e9" * 64),
    ],
)
def test_display_names_are_normalised(raw, expected):
    assert normalise_display_name(raw) == expected
    assert DeviceUpdate(display_name=raw).display_name == expected


@pytest.mark.parametrize("raw", ["", "   ", "x" * 65, "a\nb", "a\u200bb", "a\u202eb", "a\ud800", "a\u2028b", "\x00"])
def test_unsafe_display_names_are_refused(raw):
    with pytest.raises((ValueError, ValidationError)):
        normalise_display_name(raw)
    with pytest.raises(ValidationError):
        DeviceRegistration(candidate_id="cnd_" + "0" * 24, display_name=raw)


def test_request_digests_ignore_key_order_and_key_digests_hide_the_key():
    a = request_digest("register_device", {}, {"candidate_id": "c", "display_name": None})
    b = request_digest("register_device", {}, {"display_name": None, "candidate_id": "c"})
    assert a == b
    assert len(a) == 64
    assert a != request_digest("revoke_device", {}, {"candidate_id": "c", "display_name": None})
    assert key_digest("key-0123456789abcdef") != key_digest("key-0123456789abcdeg")
    assert "0123456789" not in key_digest("key-0123456789abcdef")


def test_the_feature_matrix_never_claims_what_this_runtime_cannot_do():
    consented = DeploymentFacts(True, True, "simulated", storage_consent=True)
    off = {f.feature: f.status for f in feature_matrix(DeploymentFacts(False, False, "none"))}
    on = {f.feature: f.status for f in feature_matrix(consented)}
    silent = {f.feature: f.status for f in feature_matrix(DeploymentFacts(True, True, "simulated"))}
    broken = {f.feature: f.status for f in feature_matrix(DeploymentFacts(True, False, "simulated"))}
    assert "available" not in {s for k, s in off.items() if k.startswith(("devices.", "live."))}
    # discovery needs only the transport; everything that reads or writes the registry needs the open store
    registry = {k: v for k, v in broken.items() if k.startswith(("devices.", "live.")) and k != "devices.discovery"}
    assert "available" not in set(registry.values())
    assert broken["devices.discovery"] == "available"
    assert on["devices.connection"] == "available"
    assert {k for k in on if on[k] != silent[k]} == {"devices.connection"}  # nothing is recorded without consent
    for table in (off, on, broken):
        assert table["device.battery_voltage"] != "available"
        assert table["device.haptic_alert"] != "available"
        assert table["realtime.stream"] == "requires_backend"
    assert list(off) == list(on) == list(broken)  # a stable, complete list


# ------------------------------------------------------------------------------------------------ repository
def test_registration_is_unique_per_peer_audited_and_bounded(tmp_path):
    store = make_store(tmp_path, PROTECTOR)
    try:
        repo = DeviceRepository(store)
        row, _ = repo.register(TransportKind.SIMULATED, "peer-a", "Wrist", None, NOW)
        assert (row.display_name, row.revoked, row.last_seen_at) == ("Wrist", False, None)
        with pytest.raises(DeviceAlreadyRegisteredError) as e:
            repo.register(TransportKind.SIMULATED, "peer-a", None, None, NOW)
        assert (e.value.device_id, e.value.revoked) == (row.device_id, False)
        for i in range(MAX_REGISTERED_DEVICES - 1):
            repo.register(TransportKind.SIMULATED, f"peer-{i}", None, None, NOW)
        with pytest.raises(RegistryFullError):
            repo.register(TransportKind.SIMULATED, "one-too-many", None, None, NOW)
        with store.transaction() as conn:
            kinds = [r.kind for r in conn.execute(select(storage_events.c.kind)).all()]
            details = [r.detail for r in conn.execute(select(storage_events.c.detail)).all()]
        assert kinds.count("device_registered") == MAX_REGISTERED_DEVICES
        assert not any("peer-" in (d or "") for d in details)  # audit entries name the device, not the peer
    finally:
        store.close()


def test_revocation_keeps_its_first_time_and_idempotency_records_expire(tmp_path):
    store = make_store(tmp_path, PROTECTOR)
    try:
        repo = DeviceRepository(store)
        row, _ = repo.register(TransportKind.SIMULATED, "peer-a", None, None, NOW)
        idem = IdempotencyWrite("cli_a", "revoke_device", "k" * 64, "r" * 64, 200, NOW + timedelta(hours=24))
        first = repo.revoke(row.device_id, idem, NOW)
        again = repo.revoke(row.device_id, None, NOW + timedelta(hours=1))
        assert first is not None
        assert again is not None
        assert first.revoked_at == again.revoked_at
        assert repo.revoke("dev_missing", None, NOW) is None
        rec = repo.idempotency("cli_a", "revoke_device", "k" * 64, NOW + timedelta(hours=23))
        assert rec is not None
        assert (rec.resource_id, rec.status_code) == (row.device_id, 200)
        assert repo.idempotency("cli_a", "revoke_device", "k" * 64, NOW + timedelta(hours=24)) is None
        assert repo.idempotency("cli_b", "revoke_device", "k" * 64, NOW) is None
        assert repo.purge_idempotency(NOW + timedelta(hours=23)) == 0
        assert repo.purge_idempotency(NOW + timedelta(hours=24)) == 1
        assert repo.idempotency_count() == 0
        # a record the schema refuses rolls the whole transaction back (the revocation is not recorded either)
        other, _ = repo.register(TransportKind.SIMULATED, "peer-b", None, None, NOW)
        with pytest.raises(IdempotencyCollisionError):
            repo.revoke(other.device_id, IdempotencyWrite("c", "o", "short", "r" * 64, 200, NOW), NOW)
        got = repo.get(other.device_id)
        assert got is not None
        assert got.revoked is False
    finally:
        store.close()


def test_the_gateway_refuses_a_revoked_device_at_the_store(tmp_path):
    store = make_store(tmp_path, PROTECTOR)
    try:
        repo = DeviceRepository(store)
        row, _ = repo.register(TransportKind.SIMULATED, "peer-a", None, None, NOW)
        repo.revoke(row.device_id, None, NOW)
        assert store.ensure_device(TransportKind.SIMULATED, "peer-a").revoked is True
    finally:
        store.close()


def test_the_device_management_revision_migrates_a_populated_database(tmp_path):
    """A database of the authentication revision (0002) with telemetry and devices gains the three nullable columns
    and the idempotency table; existing rows are kept and read as not revoked and unnamed."""
    store = make_store(tmp_path, PROTECTOR)
    ref = store.ensure_device(TransportKind.SIMULATED, "peer-a").ref
    with store.transaction() as conn:
        undo_session_history(conn)
        conn.execute(text("DROP INDEX ix_idempotency_records_expires_at"))
        conn.execute(text("DROP TABLE idempotency_records"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN reauthorisation_required_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN revoked_at"))
        conn.execute(text("ALTER TABLE devices DROP COLUMN display_name"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0002_authentication'"))
    store.close()
    store = make_store(tmp_path, PROTECTOR)
    try:
        assert store.schema_revision() == SCHEMA_REVISION == migrate.head_revision()
        with store.transaction() as conn:
            row = conn.execute(select(devices).where(devices.c.device_id == ref.device_id)).one()
            assert (row.display_name, row.revoked_at, row.reauthorisation_required_at) == (None, None, None)
            assert conn.execute(text("SELECT count(*) FROM idempotency_records")).scalar_one() == 0
        assert any(b.get("schema_revision") == "0002_authentication" for b in store.list_backups())
        got = DeviceRepository(store).get(ref.device_id)
        assert got is not None
        assert got.revoked is False
    finally:
        store.close()


# --------------------------------------------------------------------------------- edge rules of the service
def test_every_declarable_capability_is_classified_and_refused_ones_are_listed():
    declarable = typing.get_args(typing.get_args(DeviceInfo.model_fields["capabilities"].annotation)[0])
    assert set(declarable) == set(CAPABILITY_CLASSES)
    info = DeviceInfo.model_validate({**P4_INFO, "capabilities": [*P4_INFO["capabilities"], "finger_eda"]})
    view = capability_view("dev_" + "a" * 24, info, NOW)
    assert "finger_eda" in view.refused
    assert "finger_eda" not in view.supported_by_gateway


@sync
async def test_device_locks_are_released_when_no_one_holds_them():
    locks = ScopedLocks()
    async with locks.hold("a"), locks.hold("b"):
        assert len(locks) == 2
    assert len(locks) == 0


@sync
async def test_a_stop_reports_what_did_not_end_and_later_operations_are_refused(monkeypatch):
    svc = DeviceService(storage_enabled=True)
    with pytest.raises(RegistryUnavailableError, match="storage_unavailable"):
        svc._registry()  # never started: no open store
    assert await svc.purge_idempotency() == 0

    async def never(timeout_s: float) -> bool:
        return False

    class Gateway:
        async def stop(self, timeout_s: float) -> list[str]:
            return ["device-1"]  # a worker that did not end by itself

    monkeypatch.setattr(svc.discovery, "stop", never)
    svc.gateway = Gateway()  # type: ignore[assignment]
    async with svc._operation():
        assert svc.in_flight == 1
        unfinished = await svc.stop(0.05)  # an operation outlives the deadline
    assert unfinished == ["device_operations", "device_discovery", "gateway"]
    with pytest.raises(RegistryUnavailableError, match="stopping"):
        async with svc._operation():
            pass
    assert svc.counters.get("operations_refused_stopping") == 1


@sync
async def test_a_failed_purge_is_counted_and_left_for_the_next_interval():
    svc = DeviceService(storage_enabled=True)

    class Ingestion:
        async def call_writer(self, fn: Any, *args: Any) -> int:
            raise OSError("disk I/O error")

    svc.repo, svc.ingestion = object(), Ingestion()  # type: ignore[assignment]
    assert await svc.purge_idempotency() == 0
    assert svc.counters.get("persistence_failures") == 1


@sync
async def test_without_a_gateway_no_worker_starts_and_the_device_is_disconnected():
    svc = DeviceService(storage_enabled=True)
    row = DeviceRow(1, "dev_" + "a" * 24, TransportKind.SIMULATED, "peer", None, NOW, None, None, None)
    attempt = await svc._start_worker(row, svc._storage_admission())
    assert (attempt.accepted, attempt.state, attempt.reason) == (False, "disconnected", "transport_unavailable")
    assert svc.connection_state(row) is ConnectionState.DISCONNECTED


@sync
async def test_a_scan_ending_after_the_service_closed_lists_nothing():
    t = AdvertisingTransport()
    t.add("syn-1")
    d = DiscoveryService(t)
    d._closed = True
    await d._run(1)
    assert d.snapshot().candidates == ()
    await DiscoveryService(None)._run(1)  # start() refuses this case; the scan itself ends quietly


def test_repository_edge_cases(tmp_path):
    store = make_store(tmp_path, PROTECTOR)
    try:
        repo = DeviceRepository(store)
        assert repo.by_peers(TransportKind.SIMULATED, []) == {}
        assert repo.rename("dev_" + "0" * 24, "x") is None
        row, _ = repo.register(TransportKind.SIMULATED, "peer-a", None, None, NOW)
        assert repo.latest_compatible_assessed_at(row.pk) is None
        assert repo.latest_report(row.pk) is None
        with pytest.raises(ValueError, match="at least one origin"):
            _origins([])  # the service never asks without an origin; the query refuses it anyway
    finally:
        store.close()
