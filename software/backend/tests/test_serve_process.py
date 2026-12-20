"""The ``serve`` command as a process: start-up, graceful stop, start-up failure and exit statuses.

The process tests start the real server on a free loopback port and stop it the way an operator would (Ctrl+Break on
Windows, SIGINT and SIGTERM elsewhere). They need nothing but the local machine.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from auralis_backend import __main__ as cli
from auralis_backend import app as app_module
from auralis_backend.contracts import generate
from auralis_backend.settings import Settings

WINDOWS = sys.platform == "win32"


# --------------------------------------------------------------------------------------------- exit-status table
@pytest.mark.parametrize(
    ("started", "completed", "unfinished", "status"),
    [
        (True, True, 0, cli.EXIT_OK),
        (True, True, 2, cli.EXIT_SHUTDOWN_INCOMPLETE),  # tasks outlived the shutdown timeout
        (True, False, 0, cli.EXIT_SHUTDOWN_INCOMPLETE),  # forced stop: the lifespan shutdown never ran
        (False, False, 0, cli.EXIT_STARTUP_FAILURE),
        (False, True, 0, cli.EXIT_STARTUP_FAILURE),
    ],
)
def test_exit_status_follows_the_outcome(started: bool, completed: bool, unfinished: int, status: int) -> None:
    assert cli.serve_exit_status(started=started, shutdown_completed=completed, unfinished_tasks=unfinished) == status


def test_the_exit_statuses_are_distinct() -> None:
    codes = [cli.EXIT_OK, cli.EXIT_SHUTDOWN_INCOMPLETE, cli.EXIT_INVALID_CONFIGURATION, cli.EXIT_STARTUP_FAILURE]
    assert len(set(codes)) == 4


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "localhost"])  # noqa: S104
def test_serve_refuses_unvalidated_non_loopback_settings_before_binding(
    host: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence in depth: settings that bypassed validation still cannot open the network. Should the guard ever
    fail, the test stops at the server construction instead of binding the address."""

    def no_server(*_: object, **__: object) -> None:
        pytest.fail("serve reached the server for a non-loopback address")

    monkeypatch.setattr(uvicorn, "Server", no_server)
    settings = Settings.model_construct(bind_host=host, port=8765)
    assert cli.serve(settings) == cli.EXIT_INVALID_CONFIGURATION
    assert "loopback interface only" in capsys.readouterr().err


# ------------------------------------------------------------------------------- serve control flow (no socket)
class FakeServer:
    """Stands in for ``uvicorn.Server``: records the config and plays one outcome instead of listening."""

    outcome: str = "never_listened"

    def __init__(self, config: uvicorn.Config) -> None:
        self.config = config
        self.started = False
        self.should_exit = False

    def run(self) -> None:
        if self.outcome == "never_listened":
            raise SystemExit(cli.EXIT_STARTUP_FAILURE)  # what Uvicorn does when the bind fails
        self.started = True
        if self.outcome == "failed_after_listening":
            raise SystemExit(1)


@pytest.fixture
def fake_server(monkeypatch: pytest.MonkeyPatch) -> type[FakeServer]:
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    return FakeServer


def test_a_server_that_never_listened_is_status_3_and_handlers_are_restored(
    fake_server: type[FakeServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake_server, "outcome", "never_listened")
    before = {s: signal.getsignal(s) for s in cli.STOP_SIGNALS}
    assert cli.serve(Settings(log_format="text")) == cli.EXIT_STARTUP_FAILURE
    assert {s: signal.getsignal(s) for s in cli.STOP_SIGNALS} == before


def test_listening_without_a_completed_shutdown_is_status_1(
    fake_server: type[FakeServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fake never runs the lifespan, so the shutdown never completes: never reported as a clean stop."""
    monkeypatch.setattr(fake_server, "outcome", "listened")
    assert cli.serve(Settings(log_format="text")) == cli.EXIT_SHUTDOWN_INCOMPLETE


def test_an_exit_after_listening_is_not_swallowed(
    fake_server: type[FakeServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake_server, "outcome", "failed_after_listening")
    with pytest.raises(SystemExit):
        cli.serve(Settings(log_format="text"))


def test_an_unexpected_runtime_object_is_an_error_not_a_status(
    fake_server: type[FakeServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_create_app = app_module.create_app

    def create_app(settings: Settings, **kw: Any) -> Any:
        application = real_create_app(settings, **kw)
        application.state.runtime = object()
        return application

    monkeypatch.setattr(app_module, "create_app", create_app)
    monkeypatch.setattr(fake_server, "outcome", "listened")
    with pytest.raises(TypeError, match="unexpected runtime"):
        cli.serve(Settings(log_format="text"))


def test_serve_shows_enrolment_codes_on_its_console(
    fake_server: type[FakeServer], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_create_app = app_module.create_app
    sinks: list[Any] = []

    def create_app(settings: Settings, **kw: Any) -> Any:
        sinks.append(kw["enrolment_console"])
        return real_create_app(settings, **kw)

    monkeypatch.setattr(app_module, "create_app", create_app)
    monkeypatch.setattr(fake_server, "outcome", "listened")
    cli.serve(Settings(log_format="text"))
    [sink] = sinks
    capsys.readouterr()
    sink("console line\n")
    assert capsys.readouterr().out == "console line\n"


# ------------------------------------------------------------------------------------------ export-contracts CLI
def test_export_contracts_check_passes_on_the_checkout() -> None:
    assert cli.main(["export-contracts", "--check"]) == 0


def test_export_contracts_check_reports_differences_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["export-contracts", "--check", "--out", str(tmp_path)]) == 1
    assert "differs: openapi/planned-v1.json" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_export_contracts_outside_a_checkout_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing(*_: object, **__: object) -> list[str]:
        raise FileNotFoundError("example source is missing")

    monkeypatch.setattr(generate, "write_contracts", missing)
    assert cli.main(["export-contracts"]) == 1
    assert "needs a repository checkout" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------- processes
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start(port: int) -> subprocess.Popen[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AURALIS_BACKEND_")}
    env |= {"AURALIS_BACKEND_PORT": str(port), "AURALIS_BACKEND_LOG_FORMAT": "json", "PYTHONDONTWRITEBYTECODE": "1"}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
    return subprocess.Popen(
        [sys.executable, "-m", "auralis_backend", "serve"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )


def _wait_live(proc: subprocess.Popen[str], port: int, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"server exited early with {proc.returncode}: {proc.stderr.read() if proc.stderr else ''}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/live", timeout=1) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    proc.kill()
    pytest.fail("server did not become live")


def _events(stderr: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stderr.splitlines() if line.startswith("{")]


STOPS = [pytest.param(signal.CTRL_BREAK_EVENT, id="ctrl_break")] if WINDOWS else []  # type: ignore[attr-defined]
if not WINDOWS:
    STOPS = [pytest.param(signal.SIGINT, id="sigint"), pytest.param(signal.SIGTERM, id="sigterm")]


@pytest.mark.parametrize("stop", STOPS)
def test_a_requested_stop_shuts_down_cleanly_with_status_0(stop: int) -> None:
    port = _free_port()
    proc = _start(port)
    try:
        _wait_live(proc, port)
        proc.send_signal(stop)
        _, err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == cli.EXIT_OK, err
    events = [e for e in _events(err) if e["event"].startswith("app.")]  # http.request lines of the probe aside
    assert [e["event"] for e in events] == ["app.starting", "app.started", "app.stopping", "app.stopped", "app.exit"]
    assert events[3]["fields"]["unfinished_tasks"] == []
    assert events[4]["fields"] == {"status": 0, "outcome": "stopped_cleanly", "listened": True}
    assert "Traceback" not in err


def test_an_address_in_use_is_a_start_up_failure_with_status_3() -> None:
    blocker = socket.socket()
    if WINDOWS:
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = int(blocker.getsockname()[1])
    try:
        proc = _start(port)
        _, err = proc.communicate(timeout=60)
    finally:
        blocker.close()
    assert proc.returncode == cli.EXIT_STARTUP_FAILURE, err
    assert "Traceback" not in err
    events = _events(err)
    # Uvicorn runs the application lifespan before binding: it starts and is shut down again cleanly, and the
    # final event states that the server never listened.
    assert [e["event"] for e in events][-2:] == ["app.stopped", "app.exit"]
    assert events[-1]["fields"] == {"status": 3, "outcome": "startup_failure", "listened": False}
    assert events[-1]["level"] == "ERROR"


def test_invalid_configuration_starts_nothing_and_exits_2() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AURALIS_BACKEND_")}
    env |= {"AURALIS_BACKEND_BIND_HOST": "0.0.0.0", "PYTHONDONTWRITEBYTECODE": "1"}  # noqa: S104
    proc = subprocess.run(
        [sys.executable, "-m", "auralis_backend", "serve"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == cli.EXIT_INVALID_CONFIGURATION
    assert "loopback interface only" in proc.stderr
    assert "app.starting" not in proc.stderr
