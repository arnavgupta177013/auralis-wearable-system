"""Recovery and lifecycle of the credential state (auth/service.py, auth/repository.py).

* A revocation the store did not record (it failed) stays in force: it is applied to memory at once, retried with
  the next successful store transaction or cleanup, survives a restart through the anchor, and is never undone by a
  refresh of the revoked client.
* Stopping drains the state-changing operations in flight; nothing issued before the stop survives into the next
  start, and nothing is accepted once the stop has begun.
* Every refresh credential of a family stays known for reuse detection for the family's whole life, which is bounded
  by a maximum number of rotations.

Every wait is bounded (``asyncio.wait_for``), so a defect fails a test instead of hanging it. The store is an
in-memory database behind a controllable runner (``Gate``) standing in for the store's writer thread."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest

from _auth import ORIGIN, Clocks, Console, auth_client, auth_settings, make_service, refresh_cookie
from _auth import enrol as enrol_http
from auralis_backend.auth import repository as R
from auralis_backend.auth import service as S
from auralis_backend.auth.credentials import Scope
from auralis_backend.auth.websocket import SubscriptionAuthorizer

BOUND_S = 5.0
ADMIN = frozenset({Scope.READ, Scope.ADMIN})


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 30))


class Gate:
    """The persistent backend's runner: optionally fails, or holds a job until released (in the order given)."""

    def __init__(self) -> None:
        self.fail = False
        self.hold = False
        self.entered: asyncio.Event | None = None
        self.release: asyncio.Event | None = None
        self.jobs = 0

    def arm(self) -> None:
        """Hold the next job until ``release`` is set; ``entered`` is set once it is held."""
        self.hold, self.entered, self.release = True, asyncio.Event(), asyncio.Event()

    async def __call__(self, fn: Callable[[], Any]) -> Any:
        if self.hold and self.entered is not None and self.release is not None:
            self.hold = False
            self.entered.set()
            await self.release.wait()
        if self.fail:
            raise OSError("the store is not available")
        self.jobs += 1
        return fn()


async def persistent(
    tmp_path: Path, clocks: Clocks | None = None, console: Console | None = None, engine: Any = None, **policy: Any
) -> tuple[S.AuthService, Any, Gate]:
    engine = engine if engine is not None else R.volatile_engine()
    gate = Gate()
    svc = make_service(clocks, console, **policy)
    await svc.start_persistent(engine.begin, gate, R.CredentialAnchor(tmp_path / R.ANCHOR_NAME))
    assert svc.state == "persistent"
    return svc, engine, gate


async def enrol(svc: S.AuthService, console: Console, scopes: frozenset[Scope] | None = None) -> S.IssuedSession:
    svc.request_enrolment_code("Browser", scopes, ORIGIN)
    return await svc.enrol(console.last_code(), ORIGIN)


def stored(engine: Any) -> dict[str, R.ClientRecord]:
    """The clients as the store holds them, read directly (no service transaction runs)."""
    with engine.begin() as conn:
        return {c.client_id: c for c in R.list_clients(conn)}


async def stop(svc: S.AuthService, **kw: Any) -> Any:
    accepted = {k: v for k, v in kw.items() if k in inspect.signature(svc.stop).parameters}
    result = svc.stop(**accepted)
    if inspect.isawaitable(result):
        result = await asyncio.wait_for(result, BOUND_S)
    return result


async def until(condition: Callable[[], bool], tries: int = 1000) -> None:
    """Yield to the event loop until ``condition`` holds (bounded: a defect fails instead of hanging)."""
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


# -------------------------------------------------------------------- revocations the store did not record
def test_a_revocation_the_store_did_not_record_is_not_undone_by_a_later_refresh(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        gate.fail = False
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await svc.refresh(target.refresh_token, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(target.access_token)
        rows = stored(engine)
        assert rows[target.client.client_id].revoke_reason == "admin_revocation"
        assert rows[admin.client.client_id].revoked_at is None

    run(main())


def test_an_unrelated_successful_transaction_records_the_pending_revocation(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        gate.fail = False
        await svc.refresh(admin.refresh_token, ORIGIN)  # another client's transaction
        assert stored(engine)[target.client.client_id].revoke_reason == "admin_revocation"

    run(main())


def test_the_cleanup_retries_a_pending_revocation(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        with pytest.raises(S.AuthUnavailableError):  # still failing: retried at the next interval
            await svc.cleanup()
        assert stored(engine)[target.client.client_id].revoked_at is None
        gate.fail = False
        await svc.cleanup()
        assert stored(engine)[target.client.client_id].revoke_reason == "admin_revocation"

    run(main())


def test_readiness_reports_a_pending_revocation_until_the_store_records_it(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        ready, detail, state = svc.readiness()
        assert (ready, state) == (False, "revocation_pending")
        assert "not recorded" in detail
        assert svc.outstanding()["revocations_pending"] == 1
        gate.fail = False
        await svc.cleanup()
        assert svc.readiness() == (True, "credential state in the encrypted store", "persistent")
        assert svc.outstanding()["revocations_pending"] == 0
        assert svc.counters.get("revocations_deferred") == 1

    run(main())


def test_a_failed_revocation_still_ends_access_tickets_and_open_connections_at_once(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        principal = svc.authenticate(target.access_token)
        ticket = svc.issue_ticket(principal)
        connection = SubscriptionAuthorizer(svc, principal)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(target.access_token)
        with pytest.raises(S.AuthenticationFailedError):
            svc.consume_ticket(ticket.ticket, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError):
            svc.issue_ticket(principal)
        assert connection.still_authorized() is False
        svc.authenticate(admin.access_token)  # other clients are unaffected

    run(main())


def test_a_restart_before_the_store_records_a_revocation_revokes_every_client(tmp_path):
    """The anchor is put ahead of the database when the store misses a revocation: a start that finds the database
    behind treats it as older and revokes every client (fail closed), instead of reactivating the revoked one."""

    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        # the process ends here; the store itself was never told
        restarted, _, _ = await persistent(tmp_path, console=console, engine=engine)
        assert restarted.counters.get("state_rollbacks") == 1
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await restarted.refresh(target.refresh_token, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await restarted.refresh(admin.refresh_token, ORIGIN)

    run(main())


def test_without_a_writable_anchor_a_pending_revocation_is_reported_as_not_durable(tmp_path, monkeypatch):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        _, detail, state = svc.readiness()
        assert state == "revocation_pending"
        assert "a restart would undo it" in detail
        unfinished = await stop(svc, timeout_s=1.0)
        assert unfinished == ["authentication: revocation not recorded"]

    run(main())


def test_a_stop_records_a_pending_revocation_when_the_store_has_recovered(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        gate.fail = False
        assert await stop(svc, timeout_s=1.0) == []
        assert stored(engine)[target.client.client_id].revoke_reason == "admin_revocation"

    run(main())


def test_repeating_the_revocation_after_recovery_reports_success(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        gate.fail = False
        rec = await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        assert rec.revoke_reason == "admin_revocation"
        assert svc.readiness()[0] is True

    run(main())


def test_logout_while_the_store_fails_changes_nothing_and_can_be_repeated(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.end_session(session.refresh_token, ORIGIN)
        svc.authenticate(session.access_token)  # nothing changed: the logout did not happen
        assert svc.outstanding()["revocations_pending"] == 0
        gate.fail = False
        assert await svc.end_session(session.refresh_token, ORIGIN) is True
        assert stored(engine)[session.client.client_id].revoke_reason == "logout"

    run(main())


def test_only_active_clients_become_pending_revocations(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke("cli_" + "0" * 24, svc.authenticate(admin.access_token))
        assert svc.outstanding()["revocations_pending"] == 0
        assert svc.readiness()[2] == "persistence_failed"

    run(main())


# ----------------------------------------------------------------------------------- stop and restart
def test_an_operation_in_flight_at_the_stop_cannot_repopulate_memory(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        gate.arm()
        refreshing = asyncio.ensure_future(svc.refresh(session.refresh_token, ORIGIN))
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        stopping = asyncio.ensure_future(stop(svc, timeout_s=BOUND_S))
        await until(lambda: svc.state == "stopping")
        gate.release.set()
        renewed = await asyncio.wait_for(refreshing, BOUND_S)  # drained: it completes and returns its session
        await asyncio.wait_for(stopping, BOUND_S)
        assert svc.state == "stopped"
        assert svc.outstanding() == dict.fromkeys(svc.outstanding(), 0)
        with pytest.raises(S.AuthUnavailableError):
            svc.authenticate(renewed.access_token)

    run(main())


def test_a_restart_never_inherits_credentials_from_before_the_stop(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        gate.arm()
        refreshing = asyncio.ensure_future(svc.refresh(session.refresh_token, ORIGIN))
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        stopping = asyncio.ensure_future(stop(svc, timeout_s=BOUND_S))
        await until(lambda: svc.state == "stopping")
        gate.release.set()
        renewed = await asyncio.wait_for(refreshing, BOUND_S)
        await asyncio.wait_for(stopping, BOUND_S)
        await svc.start_persistent(engine.begin, gate, R.CredentialAnchor(tmp_path / R.ANCHOR_NAME))
        assert svc.state == "persistent"
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(renewed.access_token)  # access credentials end with the stop
        assert svc.outstanding()["access"] == 0
        again = await svc.refresh(renewed.refresh_token, ORIGIN)  # the session itself survives
        svc.authenticate(again.access_token)

    run(main())


def test_nothing_is_accepted_once_the_stop_has_begun(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        admin = await enrol(svc, console, ADMIN)
        gate.arm()
        held = asyncio.ensure_future(svc.refresh(admin.refresh_token, ORIGIN))
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        stopping = asyncio.ensure_future(stop(svc, timeout_s=BOUND_S))
        await until(lambda: svc.state == "stopping")
        assert svc.state == "stopping"
        assert svc.readiness() == (False, "stopping", "stopping")
        with pytest.raises(S.AuthUnavailableError, match="stopping"):
            await svc.refresh(session.refresh_token, ORIGIN)
        with pytest.raises(S.AuthUnavailableError, match="stopping"):
            svc.authenticate(session.access_token)
        with pytest.raises(S.AuthUnavailableError, match="stopping"):
            svc.request_enrolment_code("Browser", None, ORIGIN)
        with pytest.raises(S.AuthUnavailableError, match="stopping"):
            await svc.end_session(session.refresh_token, ORIGIN)
        assert (await svc.cleanup())["memory_expired"] == 0
        gate.release.set()
        await asyncio.wait_for(held, BOUND_S)
        assert await asyncio.wait_for(stopping, BOUND_S) == []

    run(main())


def test_a_stop_reports_work_it_could_not_finish_and_the_late_result_is_discarded(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        gate.arm()
        refreshing = asyncio.ensure_future(svc.refresh(session.refresh_token, ORIGIN))
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        unfinished = await stop(svc, timeout_s=0.05)
        assert unfinished == ["authentication: 1 operation(s) still running"]
        assert svc.state == "stopped"
        gate.release.set()
        with pytest.raises(S.AuthUnavailableError, match="stopped"):
            await asyncio.wait_for(refreshing, BOUND_S)
        assert svc.outstanding() == dict.fromkeys(svc.outstanding(), 0)  # the late completion added nothing
        assert stored(engine)[session.client.client_id].generation == 2  # the store did commit the rotation

    run(main())


def test_a_cleanup_cancelled_by_the_shutdown_is_drained_by_the_stop(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        await enrol(svc, console)
        gate.arm()
        cleaning = asyncio.ensure_future(svc.cleanup())
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        cleaning.cancel()  # the supervisor cancels the cleanup loop; the shielded purge keeps running
        with pytest.raises(asyncio.CancelledError):
            await cleaning
        stopping = asyncio.ensure_future(stop(svc, timeout_s=BOUND_S))
        await until(lambda: svc.state == "stopping")
        assert not stopping.done()  # waits for the purge
        gate.release.set()
        assert await asyncio.wait_for(stopping, BOUND_S) == []
        assert svc.outstanding()["in_flight"] == 0

    run(main())


def test_repeated_starts_and_stops_keep_no_state_between_them(tmp_path):
    async def main() -> None:
        console = Console()
        engine = R.volatile_engine()
        svc, _, gate = await persistent(tmp_path, console=console, engine=engine)
        for _ in range(3):
            session = await enrol(svc, console)
            svc.issue_ticket(svc.authenticate(session.access_token))
            svc.request_enrolment_code("Browser", None, ORIGIN)
            assert await stop(svc, timeout_s=1.0) == []
            assert svc.outstanding() == dict.fromkeys(svc.outstanding(), 0)
            await svc.start_persistent(engine.begin, gate, R.CredentialAnchor(tmp_path / R.ANCHOR_NAME))
            assert svc.outstanding()["access"] == 0
            assert svc.outstanding()["tickets"] == 0
            assert svc.outstanding()["enrolment_codes"] == 0

    run(main())


# --------------------------------------------------------------------- reuse detection over the lifetime
def test_reuse_of_an_early_refresh_credential_is_detected_after_many_rotations():
    """More rotations than the former retention (1 024) and a cleanup: the first credential is still recognised as
    a reuse and ends the family, instead of being refused as unknown."""

    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = make_service(clocks, console)
        await svc.start_volatile()
        first = await enrol(svc, console)
        current = first
        for _ in range(1100):
            clocks.advance(1)
            current = await svc.refresh(current.refresh_token, ORIGIN)
        await svc.cleanup()
        with pytest.raises(S.RefreshRefusedError, match="reused"):
            await svc.refresh(first.refresh_token, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await svc.refresh(current.refresh_token, ORIGIN)

    run(main())


def test_a_family_ends_at_its_maximum_number_of_rotations():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = make_service(clocks, console, max_refresh_generations=4)
        await svc.start_volatile()
        first = await enrol(svc, console)
        current = first
        for _ in range(3):
            clocks.advance(1)
            current = await svc.refresh(current.refresh_token, ORIGIN)
        assert current.client.generation == 4
        with pytest.raises(S.RefreshRefusedError, match="rotation_limit"):
            await svc.refresh(current.refresh_token, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(current.access_token)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await svc.refresh(current.refresh_token, ORIGIN)  # the last digest is kept until the purge
        with pytest.raises(S.RefreshRefusedError, match="unknown"):
            await svc.refresh(first.refresh_token, ORIGIN)  # the ended family's earlier digests are gone
        clients = await svc.list_clients()
        assert clients[0].revoke_reason == "expired"

    run(main())


# ------------------------------------------------------------------------------- the application lifecycle
def test_the_shutdown_reports_an_authentication_operation_it_could_not_finish(tmp_path):
    with auth_client(auth_settings(tmp_path, shutdown_timeout_s=0.2)) as c:
        enrol_http(c)
        cookie = refresh_cookie(c)
        service = c.app.state.runtime.auth
        backend = service._backend
        real_run = backend.run

        async def slow(job, covered=frozenset()):
            await asyncio.sleep(2.0)  # longer than the shutdown deadline; cancelled when the loop closes
            return await real_run(job, covered)

        backend.run = slow
        c.portal.start_task_soon(service.refresh, cookie, ORIGIN)
        c.portal.call(until, lambda: service.outstanding()["in_flight"] == 1)
    runtime = c.app.state.runtime
    assert runtime.shutdown_completed is True
    assert "authentication: 1 operation(s) still running" in runtime.unfinished_at_shutdown
    assert service.state == "stopped"


def test_operations_outliving_the_stop_change_nothing_whether_in_the_store_or_queued(tmp_path):
    async def main() -> None:
        console = Console()
        svc, _engine, gate = await persistent(tmp_path, console=console)
        first = await enrol(svc, console)
        second = await enrol(svc, console)
        gate.arm()
        held = asyncio.ensure_future(svc.refresh(first.refresh_token, ORIGIN))  # in the store
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        queued = asyncio.ensure_future(svc.refresh(second.refresh_token, ORIGIN))  # waiting for the lock
        await until(lambda: svc.outstanding()["in_flight"] == 2)
        assert await stop(svc, timeout_s=0.05) == ["authentication: 2 operation(s) still running"]
        gate.release.set()
        for unit in (held, queued):
            with pytest.raises(S.AuthUnavailableError, match="stopped"):
                await asyncio.wait_for(unit, BOUND_S)
        assert svc.outstanding() == dict.fromkeys(svc.outstanding(), 0)

    run(main())


def test_overlapping_transactions_record_a_pending_revocation_once(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        target = await enrol(svc, console)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(target.client.client_id, svc.authenticate(admin.access_token))
        gate.fail = False
        gate.arm()
        first = asyncio.ensure_future(svc.list_clients())  # held, carrying the pending revocation
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        await svc.list_clients()  # carries it too, and records it
        gate.release.set()
        await asyncio.wait_for(first, BOUND_S)  # records it again (idempotent), counted once
        assert svc.counters.get("revocations_deferred") == 1
        assert stored(engine)[target.client.client_id].revoke_reason == "admin_revocation"

    run(main())


def test_a_revocation_deferred_while_another_is_recorded_stays_pending(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        admin = await enrol(svc, console, ADMIN)
        one = await enrol(svc, console)
        two = await enrol(svc, console)
        principal = svc.authenticate(admin.access_token)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(one.client.client_id, principal)
        gate.fail = False
        gate.arm()
        recording = asyncio.ensure_future(svc.list_clients())  # carries the first revocation
        assert gate.entered is not None
        assert gate.release is not None
        await asyncio.wait_for(gate.entered.wait(), BOUND_S)
        gate.fail = True
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(two.client.client_id, principal)  # fails while the first is being recorded
        gate.fail = False
        gate.release.set()
        await asyncio.wait_for(recording, BOUND_S)
        assert svc.outstanding()["revocations_pending"] == 1
        assert svc.readiness()[2] == "revocation_pending"
        await svc.cleanup()
        rows = stored(engine)
        assert (
            rows[one.client.client_id].revoke_reason == rows[two.client.client_id].revoke_reason == "admin_revocation"
        )
        assert svc.readiness()[0] is True

    run(main())


async def overlap(
    tmp_path: Path,
    console: Console,
    before_release: Callable[[], None] | None = None,
    holder: dict[str, S.AuthService] | None = None,
) -> tuple[S.AuthService, Any, Gate, S.IssuedSession, S.IssuedSession, S.IssuedSession, asyncio.Future[Any]]:
    """Two administrative revocations the store missed, the second one failing while a transaction that carries only
    the first is on the writer. Returns once that transaction has finished (``recording`` holds its outcome)."""
    svc, engine, gate = await persistent(tmp_path, console=console)
    if holder is not None:
        holder["svc"] = svc
    admin = await enrol(svc, console, ADMIN)
    one = await enrol(svc, console)
    two = await enrol(svc, console)
    principal = svc.authenticate(admin.access_token)
    gate.fail = True
    with pytest.raises(S.AuthUnavailableError):
        await svc.revoke(one.client.client_id, principal)
    gate.fail = False
    gate.arm()
    recording = asyncio.ensure_future(svc.list_clients())  # carries the first revocation only
    assert gate.entered is not None
    assert gate.release is not None
    await asyncio.wait_for(gate.entered.wait(), BOUND_S)
    gate.fail = True
    with pytest.raises(S.AuthUnavailableError):
        await svc.revoke(two.client.client_id, principal)
    gate.fail = False
    if before_release is not None:
        before_release()
    gate.release.set()
    await asyncio.wait(
        [recording], timeout=BOUND_S
    )  # its outcome is checked by the caller (it may have been interrupted on purpose)
    assert recording.done()
    return svc, engine, gate, admin, one, two, recording


def test_recording_one_pending_revocation_keeps_the_restart_protection_of_another(tmp_path):
    """The first revocation is recorded, the second is still pending: the anchor must still be ahead of the
    database, so a restart at this point revokes every client instead of reactivating the second."""

    async def main() -> None:
        console = Console()
        svc, engine, _gate, admin, one, two, recording = await overlap(tmp_path, console)
        recording.result()
        assert svc.outstanding()["revocations_pending"] == 1
        assert svc.counters.get("revocations_deferred") == 1  # only the revocation it carried is acknowledged
        _ready, detail, state = svc.readiness()
        assert state == "revocation_pending"
        assert "the anchor makes a restart revoke every client" in detail
        assert stored(engine)[two.client.client_id].revoked_at is None  # really not recorded
        # the process ends here
        restarted, _, _ = await persistent(tmp_path, console=console, engine=engine)
        assert restarted.counters.get("state_rollbacks") == 1
        for session in (two, one, admin):
            with pytest.raises(S.RefreshRefusedError, match="revoked"):
                await restarted.refresh(session.refresh_token, ORIGIN)

    run(main())


class Crash(BaseException):
    """The process ends at this point (raised past every handler)."""


def test_a_crash_right_after_the_commit_keeps_the_other_revocation_protected(tmp_path):
    """Interrupted recovery: the transaction recording the first revocation commits, and the process ends at once,
    before anything that follows the commit runs. The second, still pending revocation must survive the restart."""

    async def main() -> None:
        console = Console()
        holder: dict[str, S.AuthService] = {}

        def crash_after_commit() -> None:
            backend = holder["svc"]._backend
            assert backend is not None
            begin = backend._transaction

            @contextlib.contextmanager
            def transaction() -> Iterator[Any]:
                with begin() as conn:
                    yield conn
                backend._transaction = begin  # once
                raise Crash  # committed; the process ends here

            backend._transaction = transaction

        _svc, engine, _gate, admin, one, two, recording = await overlap(
            tmp_path, console, crash_after_commit, holder=holder
        )
        assert isinstance(recording.exception(), Crash)
        rows = stored(engine)
        assert rows[one.client.client_id].revoke_reason == "admin_revocation"  # the commit happened
        assert rows[two.client.client_id].revoked_at is None
        restarted, _, _ = await persistent(tmp_path, console=console, engine=engine)
        assert restarted.counters.get("state_rollbacks") == 1
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await restarted.refresh(two.refresh_token, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await restarted.refresh(admin.refresh_token, ORIGIN)

    run(main())


def test_readiness_never_claims_a_restart_guarantee_the_anchor_cannot_give(tmp_path, monkeypatch):
    """The anchor becomes unwritable while the overlapping transaction runs: once it commits, nothing durable protects
    the second revocation, and readiness and the stop must say so. When the anchor works again and a transaction
    records the revocation, the service is ready."""

    async def main() -> None:
        console = Console()
        real = R.CredentialAnchor.write

        def anchor_fails() -> None:
            monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("full")))

        svc, engine, _gate, _admin, _one, two, recording = await overlap(tmp_path, console, anchor_fails)
        recording.result()
        ready, detail, state = svc.readiness()
        assert (ready, state) == (False, "revocation_pending")
        assert "a restart would undo it" in detail
        monkeypatch.setattr(R.CredentialAnchor, "write", real)
        await svc.cleanup()
        assert stored(engine)[two.client.client_id].revoke_reason == "admin_revocation"
        assert svc.readiness()[0] is True
        assert await stop(svc, timeout_s=1.0) == []

    run(main())


def test_with_every_durable_mechanism_failing_the_overlap_is_reported_at_the_stop(tmp_path, monkeypatch):
    async def main() -> None:
        console = Console()

        def anchor_fails() -> None:
            monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("full")))

        svc, _engine, gate, _admin, _one, _two, recording = await overlap(tmp_path, console, anchor_fails)
        recording.result()
        gate.fail = True  # the store fails too
        assert "a restart would undo it" in svc.readiness()[1]
        assert await stop(svc, timeout_s=1.0) == ["authentication: revocation not recorded"]

    run(main())


def test_a_start_without_a_stop_keeps_nothing_of_the_previous_run(tmp_path):
    async def main() -> None:
        console = Console()
        svc, engine, gate = await persistent(tmp_path, console=console)
        session = await enrol(svc, console)
        svc.issue_ticket(svc.authenticate(session.access_token))
        svc.request_enrolment_code("Browser", None, ORIGIN)
        await svc.start_persistent(engine.begin, gate, R.CredentialAnchor(tmp_path / R.ANCHOR_NAME))
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(session.access_token)
        assert (svc.outstanding()["tickets"], svc.outstanding()["enrolment_codes"]) == (0, 0)
        assert svc.outstanding()["clients"] == 1  # the session itself is stored and survives

    run(main())
