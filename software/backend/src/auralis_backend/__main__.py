"""Command line: ``python -m auralis_backend`` (or the ``auralis-backend`` script).

serve              run the HTTP server with the settings from the environment (AURALIS_BACKEND_*)
check-config       validate the configuration and print it (no secrets exist in this release)
export-contracts   regenerate the machine-readable contracts in software/backend/contracts/
storage-status     report the encrypted gateway store (state, schema, counts, backups); creates nothing
storage-backup     write an encrypted, verified backup (the oldest beyond the configured count are removed)
storage-rotate-key re-encrypt the database with a new key, or replace the cursor key (--purpose)
storage-retention  delete recording sessions without an open connection last received before --older-than-days
storage-restore    replace the database with a verified backup (--backup NAME); the replaced file is kept
auth-status        report the stored credential state (enrolled clients, revision, rollback anchor); no secrets
auth-reset         delete every enrolled client (--confirm); every browser must enrol again

``serve`` writes each one-time enrolment code that a browser page requests to its standard output (the gateway
console), never to the log. Keep that console private.

The storage and auth commands need the gateway stopped (the store is locked while it runs). They exit with 0 on success,
1 on failure (a stable code is printed on standard error) and 2 for an invalid configuration.

Exit statuses of ``serve``:
  0  stopped on request (Ctrl+C, Ctrl+Break, SIGTERM); the shutdown completed and no task was left running
  1  stopped, but the shutdown did not complete (forced by a second signal, or tasks outlived the timeout)
  2  invalid configuration (nothing was started)
  3  the server did not start (for example, the address is already in use)
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

if TYPE_CHECKING:
    from .settings import Settings

EXIT_OK: Final = 0
EXIT_SHUTDOWN_INCOMPLETE: Final = 1
EXIT_INVALID_CONFIGURATION: Final = 2
EXIT_STARTUP_FAILURE: Final = 3
#: Largest request line plus headers accepted by the HTTP parser (an access credential header is under 100 bytes).
MAX_HEADER_BYTES: Final = 16 * 1024

#: Signals that request a graceful stop (the set Uvicorn handles on this platform).
STOP_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM) + ((signal.SIGBREAK,) if sys.platform == "win32" else ())


EXIT_OUTCOMES: Final = {
    EXIT_OK: "stopped_cleanly",
    EXIT_SHUTDOWN_INCOMPLETE: "shutdown_incomplete",
    EXIT_INVALID_CONFIGURATION: "invalid_configuration",
    EXIT_STARTUP_FAILURE: "startup_failure",
}


def serve_exit_status(*, started: bool, shutdown_completed: bool, unfinished_tasks: int) -> int:
    """The process exit status of ``serve`` from what actually happened (never from how the stop was requested)."""
    if not started:
        return EXIT_STARTUP_FAILURE
    if not shutdown_completed or unfinished_tasks:
        return EXIT_SHUTDOWN_INCOMPLETE
    return EXIT_OK


def serve(settings: Settings) -> int:
    """Run the server until a stop signal, then report the outcome as the exit status.

    Uvicorn re-raises the stop signal after its graceful shutdown. Under the default handlers that turns Ctrl+Break
    on Windows into ``_exit(3)`` (the C runtime's default action), which is also Uvicorn's start-up failure status, so
    a clean stop and a failed start could not be told apart. The handlers installed here receive that re-raised
    signal instead, and the status comes from ``serve_exit_status``.
    """
    from .settings import NETWORK_EXPOSURE_REFUSED, is_loopback_address

    # Second, independent guard: settings built without validation (model_construct) must not open the network.
    if not is_loopback_address(settings.bind_host):
        sys.stderr.write(f"refused: {NETWORK_EXPOSURE_REFUSED}\n")
        return EXIT_INVALID_CONFIGURATION

    import uvicorn

    from .app import create_app
    from .observability import OperationalEvent, get_logger, log_event
    from .runtime import AppRuntime

    def show_on_console(message: str) -> None:
        sys.stdout.write(message)
        sys.stdout.flush()

    transport = None
    if settings.bench_usb_serial:
        # BENCH ONLY (explicit setting): the wearable's USB bench link with the diagnostic bench firmware.
        from .gateway.transport import TransportError
        from .gateway.usb_serial_bench import UsbSerialBenchTransport

        try:
            transport = UsbSerialBenchTransport(port=settings.bench_usb_serial_port)
        except TransportError as e:
            sys.stderr.write(f"refused: {e} (install requirements/bench.txt)\n")
            return EXIT_INVALID_CONFIGURATION
        sys.stdout.write(
            "BENCH MODE: USB serial bench link enabled. Diagnostic bench firmware and test fixtures only: "
            "NEVER connect a person. Physical BLE stays refused.\n"
        )
        sys.stdout.flush()

    app = create_app(settings, enrolment_console=show_on_console, dedicated_process=True, transport=transport)
    config = uvicorn.Config(
        app,
        host=settings.bind_host,
        port=settings.port,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
        # Bounds the request line and header block a client may send before the application sees the request.
        http="h11",  # the only parser installed; named so the header limit below always applies
        h11_max_incomplete_event_size=MAX_HEADER_BYTES,
        timeout_graceful_shutdown=int(settings.shutdown_timeout_s),
        ssl_certfile=str(settings.tls_certfile) if settings.tls_certfile else None,
        ssl_keyfile=str(settings.tls_keyfile) if settings.tls_keyfile else None,
    )
    server = uvicorn.Server(config)

    def on_stop_signal(_sig: int, _frame: FrameType | None) -> None:
        # Outside Uvicorn's own handling window (before it starts, or the signal it re-raises after its shutdown).
        server.should_exit = True

    previous = {s: signal.signal(s, on_stop_signal) for s in STOP_SIGNALS}
    try:
        server.run()
    except SystemExit:
        # Uvicorn exits this way when it cannot start (address in use, start-up failure); it has logged the cause.
        if server.started:
            raise
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)

    runtime = app.state.runtime
    if not isinstance(runtime, AppRuntime):
        raise TypeError("application state holds an unexpected runtime object")
    status = serve_exit_status(
        started=server.started,
        shutdown_completed=runtime.shutdown_completed,
        unfinished_tasks=len(runtime.unfinished_at_shutdown),
    )
    # The lifespan runs before the socket is bound, so app.started alone does not mean the server listened;
    # this event states the final outcome.
    log_event(
        get_logger("auralis_backend.cli"),
        OperationalEvent.APP_EXIT,
        logging.INFO if status == EXIT_OK else logging.ERROR,
        status=status,
        outcome=EXIT_OUTCOMES[status],
        listened=server.started,
    )
    return status


def _maintenance(cmd: str, settings: Settings, args: argparse.Namespace) -> int:
    """The offline maintenance commands (gateway stopped)."""
    if cmd.startswith("auth-"):
        from .cli_auth import run_auth_command

        return run_auth_command(cmd, settings, args)
    from .cli_storage import run_storage_command

    return run_storage_command(cmd, settings, args)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="auralis_backend", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("check-config")
    ex = sub.add_parser("export-contracts")
    ex.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[2] / "contracts")
    ex.add_argument("--check", action="store_true", help="fail if the committed files differ (no write)")
    sub.add_parser("storage-status")
    sub.add_parser("storage-backup")
    rk = sub.add_parser("storage-rotate-key")
    rk.add_argument("--purpose", choices=("database", "cursor"), required=True)
    rt = sub.add_parser("storage-retention")
    rt.add_argument("--older-than-days", type=int, required=True, choices=range(1, 3651), metavar="DAYS")
    rs = sub.add_parser("storage-restore")
    rs.add_argument("--backup", required=True, help="backup name as storage-status lists it")
    sub.add_parser("auth-status")
    ar = sub.add_parser("auth-reset")
    ar.add_argument("--confirm", action="store_true", help="required: every enrolled client is deleted")
    a = ap.parse_args(argv)

    from .settings import Settings

    try:
        settings = Settings()
    except ValidationError as e:
        sys.stderr.write("invalid configuration:\n")
        for err in e.errors():
            sys.stderr.write(f"  {'.'.join(str(p) for p in err['loc']) or '(settings)'}: {err['msg']}\n")
        return EXIT_INVALID_CONFIGURATION

    if a.cmd == "check-config":
        sys.stdout.write(json.dumps(settings.model_dump(mode="json"), indent=2, sort_keys=True) + "\n")
        return EXIT_OK
    if a.cmd == "export-contracts":
        from .contracts.generate import write_contracts

        try:
            changed = write_contracts(a.out, check=a.check)
        except FileNotFoundError as e:  # the examples are built from repository fixtures; nothing was written
            sys.stderr.write(f"export-contracts needs a repository checkout: {e}\n")
            return 1
        for f in changed:
            sys.stdout.write(("differs: " if a.check else "written: ") + f + "\n")
        return 1 if (a.check and changed) else 0

    if a.cmd.startswith(("storage-", "auth-")):
        return _maintenance(a.cmd, settings, a)

    return serve(settings)


if __name__ == "__main__":
    sys.exit(main())
