"""The authentication service (auth/service.py): enrolment, access credentials, rotation with reuse detection,
revocation, tickets, bounds, failure behaviour and concurrency. Clocks are controlled (UTC and monotonic)."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import Coroutine
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from _auth import ORIGIN, OTHER_ORIGIN, Clocks, Console, make_service
from auralis_backend.auth import repository as R
from auralis_backend.auth import service as S
from auralis_backend.auth.credentials import DEFAULT_SCOPES, Scope
from auralis_backend.auth.policy import LOCAL_OPERATOR_ACCESS, Principal

T = Any


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def started(clocks: Clocks | None = None, console: Console | None = None, **policy: Any) -> S.AuthService:
    svc = make_service(clocks, console, **policy)
    await svc.start_volatile()
    return svc


def code_of(console: Console) -> str:
    return console.last_code()


async def enrol(svc: S.AuthService, console: Console, scopes: frozenset[Scope] | None = None, origin: str = ORIGIN):
    svc.request_enrolment_code("Browser", scopes, origin)
    return await svc.enrol(code_of(console), origin)


# ------------------------------------------------------------------------------------------- enrolment
def test_an_older_access_credential_expires_while_a_newer_one_of_the_client_stays():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        first = await enrol(svc, console)
        clocks.advance(600)
        second = await svc.refresh(first.refresh_token, ORIGIN)
        clocks.advance(301)
        assert (await svc.cleanup())["memory_expired"] == 1
        with pytest.raises(S.AuthenticationFailedError, match="unknown"):
            svc.authenticate(first.access_token)
        assert svc.authenticate(second.access_token).client_id == first.client.client_id

    run(main())


def test_a_cleanup_with_nothing_to_do_changes_nothing():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        await enrol(svc, console)
        result = await svc.cleanup()
        assert "memory_expired" in result
        assert len(result) > 1  # the store was purged too
        assert not any(result.values())

    run(main())


def test_the_access_index_tolerates_an_entry_without_its_client_index():
    """Defensive bookkeeping: an access credential whose per-client index is gone still expires and is dropped."""

    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        a = await enrol(svc, console)
        b = await enrol(svc, console)
        svc._access_by_client.clear()  # a broken index, deliberately
        clocks.advance(900)
        with pytest.raises(S.AuthenticationFailedError, match="expired"):
            svc.authenticate(a.access_token)
        assert svc._expire_memory() == 1
        with pytest.raises(S.AuthenticationFailedError, match="unknown"):
            svc.authenticate(b.access_token)

    run(main())


def test_the_outcome_of_a_cancelled_shielded_unit_is_retrieved_quietly():
    async def main() -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.cancel()
        S._consume_result(future)  # no exception, nothing reported
        failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        failed.set_exception(RuntimeError("boom"))
        S._consume_result(failed)  # retrieved: never reported as unretrieved

    run(main())


def test_enrolment_issues_a_client_with_access_and_refresh_credentials():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        receipt = svc.request_enrolment_code("Lab laptop", None, ORIGIN)
        assert receipt.expires_at == clocks.utc + timedelta(minutes=5)
        msg = console.messages[-1]
        assert "Lab laptop" in msg
        assert ORIGIN in msg
        assert receipt.code_ref in msg
        assert "scopes      : export, read, write" in msg
        issued = await svc.enrol(code_of(console), ORIGIN)
        assert issued.client.scopes == DEFAULT_SCOPES
        assert issued.access_expires_in_s == 900
        assert issued.access_expires_at == clocks.utc + timedelta(minutes=15)
        assert issued.refresh_expires_at == clocks.utc + timedelta(days=7)
        assert issued.refresh_cookie_max_age_s == 30 * 86400
        p = svc.authenticate(issued.access_token)
        assert (p.client_id, p.scopes, p.origin) == (issued.client.client_id, DEFAULT_SCOPES, ORIGIN)
        assert svc.counters.get("enrolments") == 1

    run(main())


def test_admin_is_granted_only_when_requested():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console, frozenset({Scope.READ, Scope.ADMIN}))
        assert issued.client.scopes == {Scope.READ, Scope.ADMIN}
        assert "scopes      : admin, read" in console.messages[-1]

    run(main())


def test_an_enrolment_code_is_single_use_expires_and_is_bound_to_its_origin():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        code = code_of(console)
        await svc.enrol(code, ORIGIN)
        with pytest.raises(S.EnrolmentRefusedError, match="unknown_or_expired"):
            await svc.enrol(code, ORIGIN)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        code = code_of(console)
        clocks.advance(300)
        with pytest.raises(S.EnrolmentRefusedError, match="unknown_or_expired"):
            await svc.enrol(code, ORIGIN)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        code = code_of(console)
        with pytest.raises(S.EnrolmentRefusedError, match="origin_mismatch"):
            await svc.enrol(code, OTHER_ORIGIN)
        with pytest.raises(S.EnrolmentRefusedError, match="unknown_or_expired"):  # spent by the wrong page
            await svc.enrol(code, ORIGIN)
        with pytest.raises(S.EnrolmentRefusedError, match="malformed"):
            await svc.enrol("not-a-code", ORIGIN)
        assert svc.counters.get("enrolments_refused") == 5

    run(main())


def test_code_requests_are_validated_and_bounded():
    async def main() -> None:
        clocks = Clocks()
        svc = await started(clocks)
        with pytest.raises(S.OriginRefusedError):
            svc.request_enrolment_code("Browser", None, "http://evil.example")
        with pytest.raises(S.EnrolmentRefusedError, match="label_invalid"):
            svc.request_enrolment_code("<script>", None, ORIGIN)
        with pytest.raises(S.EnrolmentRefusedError, match="scopes_empty"):
            svc.request_enrolment_code("Browser", frozenset(), ORIGIN)
        for _ in range(4):
            svc.request_enrolment_code("Browser", None, ORIGIN)
        with pytest.raises(S.AuthLimitReachedError) as e:
            svc.request_enrolment_code("Browser", None, ORIGIN)
        assert e.value.retry_after_s == pytest.approx(300)
        clocks.advance(120)
        with pytest.raises(S.AuthLimitReachedError) as e:
            svc.request_enrolment_code("Browser", None, ORIGIN)
        assert e.value.retry_after_s == pytest.approx(180)
        clocks.advance(180)
        svc.request_enrolment_code("Browser", None, ORIGIN)  # the expired codes made room
        assert svc.outstanding()["enrolment_codes"] == 1

    run(main())


def test_without_a_console_no_code_can_exist():
    async def main() -> None:
        svc = S.AuthService(allowed_origins=[ORIGIN], console=None)
        await svc.start_volatile()
        with pytest.raises(S.AuthUnavailableError, match="console_unavailable"):
            svc.request_enrolment_code("Browser", None, ORIGIN)

        def broken(_: str) -> None:
            raise OSError("console closed")

        svc = S.AuthService(allowed_origins=[ORIGIN], console=broken)
        await svc.start_volatile()
        with pytest.raises(S.AuthUnavailableError, match="console_unavailable"):
            svc.request_enrolment_code("Browser", None, ORIGIN)
        assert svc.outstanding()["enrolment_codes"] == 0

    run(main())


def test_the_client_limit_needs_an_operator_and_keeps_the_code():
    async def main() -> None:
        console = Console()
        svc = await started(console=console, max_clients=2)
        await enrol(svc, console)
        await enrol(svc, console)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        code = code_of(console)
        with pytest.raises(S.AuthLimitReachedError) as e:
            await svc.enrol(code, ORIGIN)
        assert e.value.retry_after_s is None
        assert svc.outstanding()["enrolment_codes"] == 1

    run(main())


# ----------------------------------------------------------------------------------- access credentials
def test_access_credentials_expire_on_the_monotonic_clock():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        issued = await enrol(svc, console)
        clocks.utc -= timedelta(days=1)  # a wall-clock change does not extend or shorten it
        clocks.mono += 899
        svc.authenticate(issued.access_token)
        clocks.mono += 1
        with pytest.raises(S.AuthenticationFailedError, match="expired"):
            svc.authenticate(issued.access_token)
        with pytest.raises(S.AuthenticationFailedError, match="unknown"):
            svc.authenticate(issued.access_token)  # dropped at first sight after expiry

    run(main())


@pytest.mark.parametrize(
    ("value", "reason"), [(None, "missing"), ("Bearer x", "malformed"), ("aur_rt_" + "A" * 43, "malformed")]
)
def test_malformed_access_credentials_are_refused(value, reason):
    async def main() -> None:
        svc = await started()
        with pytest.raises(S.AuthenticationFailedError, match=reason):
            svc.authenticate(value)

    run(main())


def test_access_credentials_per_client_are_bounded_oldest_first():
    async def main() -> None:
        console = Console()
        svc = await started(console=console, max_access_per_client=2)
        first = await enrol(svc, console)
        second = await svc.refresh(first.refresh_token, ORIGIN)
        third = await svc.refresh(second.refresh_token, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(first.access_token)
        svc.authenticate(second.access_token)
        svc.authenticate(third.access_token)
        assert svc.outstanding()["access"] == 2

    run(main())


def test_an_access_credential_never_outlives_the_session():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console, refresh_absolute_ttl_s=1200, refresh_idle_ttl_s=1200)
        issued = await enrol(svc, console)
        clocks.advance(600)
        renewed = await svc.refresh(issued.refresh_token, ORIGIN)
        assert renewed.access_expires_in_s == 600
        assert renewed.refresh_cookie_max_age_s == 600

    run(main())


# --------------------------------------------------------------------------------------------- refresh
def test_refresh_rotates_and_a_reuse_revokes_every_credential_of_the_client():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        principal = svc.authenticate(issued.access_token)
        ticket = svc.issue_ticket(principal)
        renewed = await svc.refresh(issued.refresh_token, ORIGIN)
        assert renewed.refresh_token != issued.refresh_token
        assert renewed.client.generation == 2
        svc.authenticate(issued.access_token)  # still valid until it expires
        with pytest.raises(S.RefreshRefusedError, match="reused"):
            await svc.refresh(issued.refresh_token, ORIGIN)
        for token in (issued.access_token, renewed.access_token):
            with pytest.raises(S.AuthenticationFailedError):
                svc.authenticate(token)
        with pytest.raises(S.AuthenticationFailedError):
            svc.consume_ticket(ticket.ticket, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await svc.refresh(renewed.refresh_token, ORIGIN)
        assert svc.counters.get("refresh_reuse_detected") == 1

    run(main())


def test_refresh_refusals():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        issued = await enrol(svc, console)
        with pytest.raises(S.RefreshRefusedError, match="missing"):
            await svc.refresh(None, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="malformed"):
            await svc.refresh("aur_at_" + "A" * 43, ORIGIN)
        with pytest.raises(S.RefreshRefusedError, match="unknown"):
            await svc.refresh("aur_rt_" + "A" * 43, ORIGIN)
        with pytest.raises(S.OriginRefusedError):
            await svc.refresh(issued.refresh_token, OTHER_ORIGIN)
        renewed = await svc.refresh(issued.refresh_token, ORIGIN)  # the refused attempts changed nothing
        clocks.utc -= timedelta(hours=1)
        with pytest.raises(S.AuthUnavailableError, match="clock_uncertain"):
            await svc.refresh(renewed.refresh_token, ORIGIN)
        clocks.utc += timedelta(hours=1, days=7)
        with pytest.raises(S.RefreshRefusedError, match="expired"):
            await svc.refresh(renewed.refresh_token, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(renewed.access_token)

    run(main())


# ------------------------------------------------------------------------------------- logout, revoke
def test_logout_revokes_the_client_and_is_idempotent():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        assert await svc.end_session(issued.refresh_token, ORIGIN) is True
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(issued.access_token)
        assert await svc.end_session(issued.refresh_token, ORIGIN) is False  # already ended: nothing to do
        assert await svc.end_session(None, ORIGIN) is False
        assert await svc.end_session("garbage", ORIGIN) is False
        assert await svc.end_session("aur_rt_" + "B" * 43, ORIGIN) is False
        other = await enrol(svc, console)
        with pytest.raises(S.OriginRefusedError, match="origin_mismatch"):  # another configured origin
            await svc.end_session(other.refresh_token, OTHER_ORIGIN)
        svc.authenticate(other.access_token)

    run(main())


def test_administrative_revocation():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        admin = await enrol(svc, console, frozenset({Scope.READ, Scope.ADMIN}))
        other = await enrol(svc, console)
        by = svc.authenticate(admin.access_token)
        rec = await svc.revoke(other.client.client_id, by)
        assert rec.revoke_reason == "admin_revocation"
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(other.access_token)
        with pytest.raises(S.RefreshRefusedError, match="revoked"):
            await svc.refresh(other.refresh_token, ORIGIN)
        with pytest.raises(S.ClientNotFoundError):
            await svc.revoke("cli_" + "0" * 24, by)
        with pytest.raises(S.ClientNotFoundError):
            await svc.revoke("../etc", by)
        listed = {c.client_id: svc.client_state(c) for c in await svc.list_clients()}
        assert listed == {admin.client.client_id: "active", other.client.client_id: "revoked"}
        with pytest.raises(S.AuthenticationFailedError):
            svc.require_active(svc.authenticate(other.access_token) if False else _principal(other.client))
        svc.require_active(by)

    run(main())


def _principal(rec: R.ClientRecord) -> Principal:

    return Principal(rec.client_id, rec.scopes, rec.origin, LOCAL_OPERATOR_ACCESS, rec.absolute_expires_at)


# --------------------------------------------------------------------------------------------- tickets
def test_tickets_are_single_use_short_lived_and_bound_to_the_origin():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        p = svc.authenticate((await enrol(svc, console)).access_token)
        t = svc.issue_ticket(p)
        assert t.expires_at == clocks.utc + timedelta(seconds=30)
        admitted = svc.consume_ticket(t.ticket, ORIGIN)
        assert (admitted.client_id, admitted.scopes) == (p.client_id, p.scopes)
        with pytest.raises(S.AuthenticationFailedError, match="unknown_or_used"):
            svc.consume_ticket(t.ticket, ORIGIN)
        t = svc.issue_ticket(p)
        clocks.advance(30)
        with pytest.raises(S.AuthenticationFailedError, match="expired"):
            svc.consume_ticket(t.ticket, ORIGIN)
        t = svc.issue_ticket(p)
        with pytest.raises(S.OriginRefusedError):
            svc.consume_ticket(t.ticket, OTHER_ORIGIN)
        with pytest.raises(S.AuthenticationFailedError, match="unknown_or_used"):
            svc.consume_ticket(t.ticket, ORIGIN)  # spent by the refused attempt
        for bad, reason in ((None, "missing"), ("aur_at_" + "A" * 43, "malformed")):
            with pytest.raises(S.AuthenticationFailedError, match=reason):
                svc.consume_ticket(bad, ORIGIN)
        assert svc.counters.get("tickets_consumed") == 1
        assert svc.counters.get("tickets_refused") == 6

    run(main())


def test_outstanding_tickets_are_bounded():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console, max_tickets=3)
        p = svc.authenticate((await enrol(svc, console)).access_token)
        for _ in range(3):
            svc.issue_ticket(p)
        with pytest.raises(S.AuthLimitReachedError) as e:
            svc.issue_ticket(p)
        assert e.value.retry_after_s == pytest.approx(30)
        clocks.advance(30)
        svc.issue_ticket(p)

    run(main())


# ---------------------------------------------------------------------------------- failure behaviour
def test_nothing_is_served_before_start_or_after_stop():
    async def main() -> None:
        svc = make_service()
        assert svc.readiness() == (False, "starting", "initializing")
        with pytest.raises(S.AuthUnavailableError):
            svc.authenticate("aur_at_" + "A" * 43)
        with pytest.raises(S.AuthUnavailableError):
            svc.request_enrolment_code("Browser", None, ORIGIN)
        with pytest.raises(S.AuthUnavailableError):
            svc.consume_ticket("aur_wt_" + "A" * 43, ORIGIN)
        await svc.start_volatile()
        assert svc.readiness()[0] is True
        assert svc.mode == "volatile"
        assert await svc.stop() == []
        assert svc.readiness() == (False, "stopped", "stopped")
        assert await svc.stop() == []  # already stopped
        with pytest.raises(S.AuthUnavailableError):
            await svc.enrol("aur_ec_" + "A" * 43, ORIGIN)

    run(main())


def test_unavailable_storage_has_no_fallback():
    svc = make_service()
    svc.mark_unavailable("key_rejected")
    assert svc.readiness() == (
        False,
        "the credential store is not available; nothing is accepted",
        "storage_unavailable",
    )
    with pytest.raises(S.AuthUnavailableError):
        svc.authenticate("aur_at_" + "A" * 43)


class FlakyBackend(R.CredentialBackend):
    def __init__(self, inner: R.CredentialBackend) -> None:
        super().__init__(inner.mode, inner._transaction, None, None)
        self.fail_with: BaseException | None = None

    def run_sync(self, job, covered=frozenset()):
        if self.fail_with is not None:
            raise self.fail_with
        return super().run_sync(job, covered)


def test_a_failing_store_answers_unavailable_and_recovers():

    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        flaky = FlakyBackend(svc._backend)
        svc._backend = flaky
        flaky.fail_with = OperationalError("UPDATE", {}, Exception("disk I/O error"))
        with pytest.raises(S.AuthUnavailableError, match="persistence_failed"):
            await svc.refresh(issued.refresh_token, ORIGIN)
        assert svc.readiness()[2] == "persistence_failed"
        svc.authenticate(issued.access_token)  # issued access keeps working (memory only)
        p = svc.authenticate(issued.access_token)
        with pytest.raises(S.AuthUnavailableError):
            await svc.revoke(issued.client.client_id, p)
        with pytest.raises(S.AuthenticationFailedError):  # revocation took effect in memory first
            svc.authenticate(issued.access_token)
        assert svc.readiness()[2] == "revocation_pending"
        flaky.fail_with = None
        with pytest.raises(S.RefreshRefusedError, match="revoked"):  # the pending revocation is recorded first
            await svc.refresh(issued.refresh_token, ORIGIN)
        assert svc.readiness()[0] is True
        assert svc.counters.get("persistence_failures") == 2
        assert svc.counters.get("revocations_deferred") == 1

    run(main())


def test_an_invalid_state_found_at_run_time_stops_everything():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        flaky = FlakyBackend(svc._backend)
        svc._backend = flaky
        flaky.fail_with = R.CredentialStateInvalidError("bad row")
        with pytest.raises(S.AuthUnavailableError, match="credential_state_invalid"):
            await svc.refresh(issued.refresh_token, ORIGIN)
        assert svc.state == "credential_state_invalid"
        assert svc.outstanding()["access"] == 0
        with pytest.raises(S.AuthUnavailableError):
            svc.authenticate(issued.access_token)
        assert "auth-reset" in svc.readiness()[1]

    run(main())


def test_start_reports_an_invalid_or_unreachable_store():
    async def failing_runner(fn):
        raise OSError("unreachable")

    async def main() -> None:
        engine = R.volatile_engine()
        svc = make_service()
        await svc.start_persistent(engine.begin, failing_runner, R.CredentialAnchor(_tmp() / R.ANCHOR_NAME))
        assert svc.state == "storage_unavailable"

        with engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO storage_metadata (name, value) VALUES ('credential_revision', 'x')")

        async def runner(fn):
            return fn()

        svc = make_service()
        await svc.start_persistent(engine.begin, runner, R.CredentialAnchor(_tmp() / R.ANCHOR_NAME))
        assert svc.state == "credential_state_invalid"

    run(main())


def _tmp():

    return Path(tempfile.mkdtemp())


# ------------------------------------------------------------------------------------------- cleanup
def test_cleanup_drops_expired_memory_and_purges_the_store():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console)
        idle = await enrol(svc, console)
        p = svc.authenticate(idle.access_token)
        svc.issue_ticket(p)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        clocks.advance(900)
        assert (await svc.cleanup())["memory_expired"] == 3
        clocks.advance(7 * 86400)
        result = await svc.cleanup()
        assert result["expired"] == 1
        assert svc.outstanding()["clients"] == 0
        await svc.stop()
        assert await svc.cleanup() == {"memory_expired": 0}

    run(main())


def test_the_cleanup_loop_survives_an_unavailable_store(monkeypatch):
    async def main() -> None:
        svc = await started(cleanup_interval_s=0.001)
        calls = {"n": 0}

        async def cleanup() -> dict[str, int]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise S.AuthUnavailableError("persistence_failed")
            raise asyncio.CancelledError

        monkeypatch.setattr(svc, "cleanup", cleanup)
        with pytest.raises(asyncio.CancelledError):
            await svc.run_cleanup()
        assert calls["n"] == 2

    run(main())


# ---------------------------------------------------------------------------------------- concurrency
def test_concurrent_refreshes_with_one_credential_cannot_both_succeed():
    """Strict rotation: of two refreshes presenting the same credential, one rotates and the other is a reuse,
    which ends the session (the frontend refreshes single-flight; see the integration guide)."""

    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        results = await asyncio.gather(
            *(svc.refresh(issued.refresh_token, ORIGIN) for _ in range(5)), return_exceptions=True
        )
        ok = [r for r in results if isinstance(r, S.IssuedSession)]
        refused = [r for r in results if isinstance(r, S.RefreshRefusedError)]
        assert len(ok) == 1
        # the first refused one is the reuse that ends the family; the others present a digest of the ended family,
        # which is no longer stored (only its last digest is kept): unknown, refused all the same
        assert sorted(r.reason for r in refused) == ["reused", "unknown", "unknown", "unknown"]
        with pytest.raises(S.AuthenticationFailedError):
            svc.authenticate(ok[0].access_token)

    run(main())


def test_concurrent_enrolments_with_one_code_create_one_client():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        svc.request_enrolment_code("Browser", None, ORIGIN)
        code = code_of(console)
        results = await asyncio.gather(*(svc.enrol(code, ORIGIN) for _ in range(8)), return_exceptions=True)
        assert sum(isinstance(r, S.IssuedSession) for r in results) == 1
        assert sum(isinstance(r, S.EnrolmentRefusedError) for r in results) == 7
        assert len(await svc.list_clients()) == 1

    run(main())


def test_revocation_racing_a_refresh_leaves_no_valid_credential():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        admin = svc.authenticate((await enrol(svc, console, frozenset({Scope.ADMIN, Scope.READ}))).access_token)
        for _ in range(10):
            victim = await enrol(svc, console)
            results = await asyncio.gather(
                svc.refresh(victim.refresh_token, ORIGIN),
                svc.revoke(victim.client.client_id, admin),
                return_exceptions=True,
            )
            for r in results:
                if isinstance(r, S.IssuedSession):
                    with pytest.raises(S.AuthenticationFailedError):
                        svc.authenticate(r.access_token)
            with pytest.raises(S.AuthenticationFailedError):
                svc.authenticate(victim.access_token)
            with pytest.raises(S.RefreshRefusedError):
                await svc.refresh(victim.refresh_token, ORIGIN)

    run(main())


def test_a_cancelled_refresh_still_completes_in_the_store_and_in_memory():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        gate = asyncio.Event()
        real_db = svc._db

        async def slow_db(job):
            await gate.wait()
            return await real_db(job)

        svc._db = slow_db  # type: ignore[method-assign]
        task = asyncio.ensure_future(svc.refresh(issued.refresh_token, ORIGIN))
        await asyncio.sleep(0)
        task.cancel()
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.01)  # the shielded unit finishes
        svc._db = real_db  # type: ignore[method-assign]
        # the rotation happened: the old credential is now a reuse, which ends the session (consistently)
        with pytest.raises(S.RefreshRefusedError, match="reused"):
            await svc.refresh(issued.refresh_token, ORIGIN)
        assert svc.outstanding()["clients"] == 0

    run(main())


def test_memory_stays_bounded_under_many_requests():
    async def main() -> None:
        console, clocks = Console(), Clocks()
        svc = await started(clocks, console, max_clients=3, max_tickets=5, max_access_per_client=2)
        sessions = [await enrol(svc, console) for _ in range(3)]
        for _ in range(50):
            for s in sessions:
                p = svc.authenticate(s.access_token)
                with contextlib.suppress(S.AuthLimitReachedError):
                    svc.issue_ticket(p)
            clocks.advance(1)
        for i, s in enumerate(sessions):
            current = s
            for _ in range(20):
                current = await svc.refresh(current.refresh_token, ORIGIN)
            sessions[i] = current
        sizes = svc.outstanding()
        assert sizes["clients"] == 3
        assert sizes["access"] <= 6
        assert sizes["tickets"] <= 5
        assert sizes["rate_buckets"] == 0

    run(main())


def test_no_ticket_is_issued_to_a_principal_whose_client_was_revoked():
    async def main() -> None:
        console = Console()
        svc = await started(console=console)
        issued = await enrol(svc, console)
        principal = svc.authenticate(issued.access_token)
        await svc.end_session(issued.refresh_token, ORIGIN)
        with pytest.raises(S.AuthenticationFailedError, match="revoked"):
            svc.issue_ticket(principal)
        assert svc.outstanding()["tickets"] == 0

    run(main())
