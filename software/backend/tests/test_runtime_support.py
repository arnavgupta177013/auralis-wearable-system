"""Logging redaction, component readiness, task supervision, reconnect backoff, runtime self-check and the CLI."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import random

import pytest

from auralis_backend import __main__ as cli
from auralis_backend.ble.reconnect import ReconnectPolicy
from auralis_backend.lifecycle import ComponentRegistry, ComponentStatus, TaskLimitError, TaskSupervisor
from auralis_backend.observability import (
    REDACTED,
    OperationalEvent,
    configure_logging,
    get_logger,
    log_event,
    redact_fields,
)
from auralis_backend.runtime import PLANNED_COMPONENTS, ble_policy_self_check


# ------------------------------------------------------------------------------------------------- redaction
def test_physiological_and_secret_fields_are_redacted_recursively():
    out = redact_fields(
        {
            "device": "dev_x",
            "logit": 0.7,
            "Authorization": "Bearer abc",
            "user_email": "a@b.c",
            "nested": {"hr_mean_bpm": 71.0, "count": 3},
            "items": [{"threshold": 0.06}, {"window_alert": True}],
        }
    )
    assert out["device"] == "dev_x"
    assert out["logit"] == REDACTED
    assert out["Authorization"] == REDACTED
    assert out["user_email"] == REDACTED
    assert out["nested"] == {"hr_mean_bpm": REDACTED, "count": 3}
    assert out["items"] == [{"threshold": REDACTED}, {"window_alert": REDACTED}]


def _capture(fmt: str) -> tuple[logging.Logger, io.StringIO]:
    buf = io.StringIO()
    configure_logging("DEBUG", fmt, stream=buf)
    return get_logger("auralis_backend.tests"), buf


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_the_handler_redacts_whatever_the_caller_passes(fmt):
    log, buf = _capture(fmt)
    log_event(log, OperationalEvent.BLE_RECORD_REJECTED, logit=0.91, eda_slope_rel=1.5, password="pw", reason="x")
    text = buf.getvalue()
    assert "0.91" not in text
    assert "1.5" not in text
    assert "pw" not in text.replace("password", "")
    assert "ble.record_rejected" in text
    configure_logging("INFO", "text")


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_exception_details_are_type_and_location_only(fmt):
    log, buf = _capture(fmt)

    def fail() -> None:
        raise ValueError("hr_mean_bpm=88.25 for subject S7")

    try:
        fail()
    except ValueError:
        log_event(log, OperationalEvent.TASK_FAILED, logging.ERROR, exc_info=True, task="t")
    text = buf.getvalue()
    assert "ValueError" in text
    assert "test_runtime_support.py:" in text
    assert "88.25" not in text
    assert "S7" not in text
    configure_logging("INFO", "text")


def test_json_lines_are_parseable_with_stable_keys():
    log, buf = _capture("json")
    log_event(log, OperationalEvent.APP_STARTED, ready=True)
    doc = json.loads(buf.getvalue().splitlines()[-1])
    assert set(doc) == {"ts", "level", "logger", "event", "fields"}
    assert doc["event"] == "app.started"
    assert doc["ts"].endswith("+00:00")
    configure_logging("INFO", "text")


def test_configure_logging_is_idempotent_and_does_not_touch_the_root_logger():
    root_handlers = list(logging.getLogger().handlers)
    configure_logging("INFO", "json")
    configure_logging("INFO", "text")
    tree = logging.getLogger("auralis_backend")
    assert sum(getattr(h, "_auralis_handler", False) for h in tree.handlers) == 1
    assert tree.propagate is False
    assert logging.getLogger().handlers == root_handlers


def test_event_names_are_stable_dotted_identifiers():
    for e in OperationalEvent:
        assert e.value.count(".") == 1
        assert e.value == e.value.lower()


# -------------------------------------------------------------------------------------------------- lifecycle
def test_registry_is_ready_only_when_every_required_component_is_ready():
    reg = ComponentRegistry()
    assert not reg.ready()  # nothing required yet: not ready
    reg.set("a", ComponentStatus.READY, required=True, detail="")
    reg.set("b", ComponentStatus.NOT_IMPLEMENTED, required=False, detail="planned")
    assert reg.ready()
    reg.set("c", ComponentStatus.NOT_READY, required=True, detail="")
    assert not reg.ready()


def test_a_not_implemented_component_cannot_be_required():
    with pytest.raises(ValueError, match="not-implemented"):
        ComponentRegistry().set("x", ComponentStatus.NOT_IMPLEMENTED, required=True, detail="")


def test_planned_components_are_never_required():
    assert set(PLANNED_COMPONENTS) >= {"ble_transport", "persistence", "application_api", "authentication"}


def test_policy_self_check_passes_for_the_installed_reference_client():
    assert ble_policy_self_check() == []


def test_supervisor_bounds_names_and_failures():
    asyncio.run(_bounds_names_and_failures())


async def _bounds_names_and_failures() -> None:
    sup = TaskSupervisor(max_tasks=2)
    gate = asyncio.Event()

    async def wait() -> None:
        await gate.wait()

    async def fail() -> None:
        raise ValueError("contains 0.7 logit")

    sup.spawn("a", wait())
    with pytest.raises(ValueError, match="already running"):
        sup.spawn("a", wait())
    sup.spawn("f", fail())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sup.failures == [("f", "ValueError")]
    sup.spawn("b", wait())
    with pytest.raises(TaskLimitError):
        sup.spawn("c", wait())
    gate.set()
    await asyncio.sleep(0)
    assert await sup.shutdown(1.0) == []
    with pytest.raises(RuntimeError, match="shut down"):
        sup.spawn("late", wait())


def test_supervisor_shutdown_reports_tasks_that_outlive_the_timeout():
    asyncio.run(_outlives_timeout())


async def _outlives_timeout() -> None:
    sup = TaskSupervisor()

    async def slow_to_stop() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)  # cleanup longer than the shutdown timeout
            raise

    task = sup.spawn("slow", slow_to_stop())
    await asyncio.sleep(0)
    assert await sup.shutdown(0.05) == ["slow"]
    await asyncio.wait([task])
    assert task.cancelled()


# -------------------------------------------------------------------------------------------- reconnect policy
def test_reconnect_backoff_is_bounded_and_ends():
    p = ReconnectPolicy()
    rng = random.Random(0)
    delays = [p.delay_s(n, rng) for n in range(1, p.max_attempts + 2)]
    assert all(d is not None for d in delays[: p.max_attempts])
    assert delays[p.max_attempts] is None
    assert all(0 < d <= p.max_delay_s for d in delays[: p.max_attempts])
    assert delays[1] > delays[0]
    assert ReconnectPolicy().delay_s(30) is None
    assert ReconnectPolicy(jitter_fraction=0).delay_s(7) == 60.0  # capped
    with pytest.raises(ValueError, match="start at 1"):
        p.delay_s(0)


def test_reconnect_policy_rejects_nonsense():
    for kw in ({"base_delay_s": 0}, {"jitter_fraction": 1}, {"factor": 0.5}, {"max_attempts": 0}, {"base_delay_s": 90}):
        with pytest.raises(ValueError, match="invalid reconnect policy"):
            ReconnectPolicy(**kw)


# ------------------------------------------------------------------------------------------------------- CLI
def test_check_config_prints_the_validated_settings(capsys, monkeypatch):
    monkeypatch.setenv("AURALIS_BACKEND_PORT", "9002")
    assert cli.main(["check-config"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 9002


def test_invalid_configuration_exits_with_status_2(capsys, monkeypatch):
    monkeypatch.setenv("AURALIS_BACKEND_BIND_HOST", "0.0.0.0")  # noqa: S104
    assert cli.main(["check-config"]) == 2
    assert "loopback interface only" in capsys.readouterr().err
