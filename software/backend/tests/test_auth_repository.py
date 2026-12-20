"""Stored credential state (auth/repository.py): rotation with reuse detection, revocation, purge, validation of every
stored row, and the rollback anchor. Run on the volatile backend (the same SQL the encrypted store runs; the
encrypted path is covered by test_auth_persistence.py)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, text, update

from auralis_backend.auth import repository as R
from auralis_backend.auth.credentials import AuthPolicy, CredentialKind, Scope, credential_hash, generate
from auralis_backend.persistence.schema import auth_clients, auth_refresh_tokens, storage_metadata

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
POLICY = AuthPolicy()
ORIGIN = "http://127.0.0.1:5173"
OTHER_ORIGIN = "http://localhost:5173"


@pytest.fixture
def engine():
    e = R.volatile_engine()
    yield e
    e.dispose()


def record(n: int = 1, **kw) -> R.ClientRecord:
    base = {
        "client_id": f"cli_{n:024x}",
        "label": f"Browser {n}",
        "scopes": frozenset({Scope.READ, Scope.WRITE}),
        "origin": ORIGIN,
        "created_at": T0,
        "refreshed_at": T0,
        "absolute_expires_at": T0 + timedelta(seconds=POLICY.refresh_absolute_ttl_s),
        "generation": 1,
    }
    return R.ClientRecord(**(base | kw))


def digest() -> str:
    return credential_hash(generate(CredentialKind.REFRESH))


def enrolled(engine, n: int = 1) -> tuple[R.ClientRecord, str]:
    rec, d = record(n), digest()
    with engine.begin() as conn:
        R.create_client(conn, rec, d)
    return rec, d


def rotate(engine, presented: str, new: str, now: datetime = T0, origin: str = ORIGIN) -> R.Rotation:
    with engine.begin() as conn:
        return R.rotate_refresh(conn, presented, new, now=now, policy=POLICY, origin=origin)


def test_times_round_trip_at_microsecond_precision():
    t = datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=UTC)
    assert R.parse_ts(R.ts(t)) == t
    for bad in (None, 5, "2026-12-01", "2026-12-01T12:00:00.000000X", "2026-13-01T12:00:00.000000Z"):
        with pytest.raises(R.CredentialStateInvalidError):
            R.parse_ts(bad)


def test_scopes_are_stored_canonically_and_validated():
    assert R.scopes_text(frozenset({Scope.WRITE, Scope.READ})) == "read,write"
    assert R.parse_scopes("read,write") == {Scope.READ, Scope.WRITE}
    for bad in ("", None, "write,read", "read,read", "read,root", "read, write"):
        with pytest.raises(R.CredentialStateInvalidError):
            R.parse_scopes(bad)


def test_enrolment_stores_only_a_digest_and_bumps_the_revision(engine):
    rec, d = enrolled(engine)
    with engine.connect() as conn:
        revision, clients = R.load_state(conn)
        tokens = conn.execute(select(auth_refresh_tokens)).all()
    assert revision == 1
    assert clients == [rec]
    assert [(t.token_hash, t.state, t.generation) for t in tokens] == [(d, "current", 1)]


def test_rotation_retires_the_presented_digest_and_makes_the_new_one_current(engine):
    _rec, d1 = enrolled(engine)
    d2 = digest()
    later = T0 + timedelta(hours=1)
    rot = rotate(engine, d1, d2, later)
    assert rot.outcome == "rotated"
    assert rot.client is not None
    assert (rot.client.generation, rot.client.refreshed_at) == (2, later)
    with engine.connect() as conn:
        states = dict(conn.execute(select(auth_refresh_tokens.c.token_hash, auth_refresh_tokens.c.state)).all())
        assert R.revision(conn) == 2
    assert states == {d1: "retired", d2: "current"}


def test_presenting_a_rotated_out_credential_revokes_the_whole_family(engine):
    _, d1 = enrolled(engine)
    d2, d3 = digest(), digest()
    assert rotate(engine, d1, d2).outcome == "rotated"
    reuse = rotate(engine, d1, d3)
    assert reuse.outcome == "reused"
    assert reuse.client is not None
    assert reuse.client.revoke_reason == "refresh_reuse"
    # the legitimate holder of the current credential is refused too: theft cannot be told from the owner
    assert rotate(engine, d2, digest()).outcome == "revoked"
    with engine.connect() as conn:
        assert conn.execute(select(auth_refresh_tokens).where(auth_refresh_tokens.c.state == "current")).all() == []


def test_a_rotated_out_credential_is_a_reuse_from_any_origin(engine):
    _, d1 = enrolled(engine)
    rotate(engine, d1, digest())
    assert rotate(engine, d1, digest(), origin="http://localhost:5173").outcome == "reused"


def test_another_origin_is_refused_without_any_change(engine):
    _, d1 = enrolled(engine)
    assert rotate(engine, d1, digest(), origin="http://localhost:5173").outcome == "origin_mismatch"
    with engine.connect() as conn:
        assert R.revision(conn) == 1
    assert rotate(engine, d1, digest()).outcome == "rotated"


def test_an_unknown_digest_changes_nothing(engine):
    enrolled(engine)
    assert rotate(engine, digest(), digest()) == R.Rotation("unknown")
    with engine.connect() as conn:
        assert R.revision(conn) == 1


def test_idle_and_absolute_expiry_end_the_family(engine):
    _, d1 = enrolled(engine)
    idle = T0 + timedelta(seconds=POLICY.refresh_idle_ttl_s)
    rot = rotate(engine, d1, digest(), idle)
    assert rot.outcome == "expired"
    assert rot.client is not None
    assert rot.client.revoke_reason == "expired"
    assert rot.client.state(idle, POLICY) == "expired"
    # absolute: refreshed regularly, still ends 30 days after enrolment
    _, d = enrolled(engine, 2)
    now = T0
    for _ in range(4):
        now += timedelta(days=6)
        new = digest()
        assert rotate(engine, d, new, now).outcome == "rotated"
        d = new
    assert rotate(engine, d, digest(), T0 + timedelta(days=30)).outcome == "expired"


def test_a_clock_set_back_refuses_the_refresh_without_extending_anything(engine):
    _, d1 = enrolled(engine)
    later = T0 + timedelta(days=1)
    d2 = digest()
    rotate(engine, d1, d2, later)
    back = later - timedelta(seconds=POLICY.clock_rollback_tolerance_s + 1)
    assert rotate(engine, d2, digest(), back).outcome == "time_uncertain"
    within = later - timedelta(seconds=POLICY.clock_rollback_tolerance_s)
    assert rotate(engine, d2, digest(), within).outcome == "rotated"


def test_revocation_is_idempotent_and_ends_the_current_credential(engine):
    rec, d1 = enrolled(engine)
    with engine.begin() as conn:
        first = R.revoke_client(conn, rec.client_id, "admin_revocation", T0)
    with engine.begin() as conn:
        again = R.revoke_client(conn, rec.client_id, "logout", T0 + timedelta(seconds=5))
        assert R.revoke_client(conn, "cli_" + "f" * 24, "logout", T0) is None
        assert R.revision(conn) == 2
    assert first is not None
    assert again is not None
    assert (first.revoke_reason, again.revoke_reason) == ("admin_revocation", "admin_revocation")
    assert again.state(T0, POLICY) == "revoked"
    assert rotate(engine, d1, digest()).outcome == "revoked"


def test_logout_by_refresh_credential(engine):
    rec, d1 = enrolled(engine)
    with engine.begin() as conn:
        assert R.revoke_by_refresh(conn, digest(), T0, ORIGIN) == R.Logout("unknown")
        refused = R.revoke_by_refresh(conn, d1, T0, OTHER_ORIGIN)  # another origin: nothing changes
        assert refused.outcome == "origin_mismatch"
        assert R.load_state(conn)[1][0].revoked_at is None
        found = R.revoke_by_refresh(conn, d1, T0, ORIGIN)
        again = R.revoke_by_refresh(conn, d1, T0, ORIGIN)
    assert (found.outcome, found.client and found.client.client_id) == ("logout", rec.client_id)
    assert again.outcome == "ended"
    _rec2, d2 = enrolled(engine, 2)
    rotate(engine, d2, digest())
    with engine.begin() as conn:
        before = R.revision(conn)
        stale = R.revoke_by_refresh(conn, d2, T0, OTHER_ORIGIN)  # a reuse ends the family whatever the origin
        assert R.revision(conn) == before + 1
    assert stale.outcome == "refresh_reuse"
    assert stale.client is not None
    assert stale.client.revoke_reason == "refresh_reuse"


def test_revoke_all_and_delete_all(engine):
    enrolled(engine, 1)
    enrolled(engine, 2)
    with engine.begin() as conn:
        assert sorted(R.revoke_all(conn, "state_rollback", T0)) == [f"cli_{1:024x}", f"cli_{2:024x}"]
        assert R.revoke_all(conn, "state_rollback", T0) == []
        before = R.revision(conn)
        assert R.delete_all(conn) == 2
        assert R.revision(conn) == before + 1
        assert R.load_state(conn)[1] == []


def generations(engine, client_pk: int) -> list[int]:
    with engine.connect() as conn:
        return sorted(
            conn.execute(
                select(auth_refresh_tokens.c.generation).where(auth_refresh_tokens.c.client_pk == client_pk)
            ).scalars()
        )


def rotated(engine, d: str, times: int) -> str:
    for _ in range(times):
        new = digest()
        assert rotate(engine, d, new).outcome == "rotated"
        d = new
    return d


@pytest.mark.parametrize("how", ["logout", "admin_revocation", "reuse", "expiry", "revoke_all", "purge_expiry"])
def test_a_family_that_ends_keeps_only_its_last_digest_and_a_live_family_keeps_all(engine, how):
    rec, first = enrolled(engine, 1)
    current = rotated(engine, first, 5)  # generations 1-6
    _, other_first = enrolled(engine, 2)
    rotated(engine, other_first, 3)  # a live family beside it: generations 1-4
    later = T0 + timedelta(seconds=1)
    with engine.begin() as conn:
        if how == "logout":
            assert R.revoke_by_refresh(conn, current, later, ORIGIN).outcome == "logout"
        elif how == "admin_revocation":
            R.revoke_client(conn, rec.client_id, "admin_revocation", later)
        elif how == "reuse":
            assert R.rotate_refresh(conn, first, digest(), now=later, policy=POLICY, origin=ORIGIN).outcome == "reused"
        elif how == "expiry":
            late = T0 + timedelta(days=31)
            assert R.rotate_refresh(conn, current, digest(), now=late, policy=POLICY, origin=ORIGIN).outcome == (
                "expired"
            )
        elif how == "revoke_all":
            R.revoke_all(conn, "state_rollback", later)
        else:
            R.purge(conn, T0 + timedelta(days=31), POLICY)
    assert generations(engine, 1) == [6]  # the last digest only, until the purge
    expected_other = [4] if how in ("revoke_all", "purge_expiry") else [1, 2, 3, 4]
    assert generations(engine, 2) == expected_other
    with engine.begin() as conn:
        R.load_state(conn)  # still a valid state
        assert R.rotate_refresh(conn, current, digest(), now=later, policy=POLICY, origin=ORIGIN).outcome == "revoked"


def test_purge_expires_and_deletes_ended_clients_but_keeps_every_digest_of_a_live_family(engine):
    policy = AuthPolicy()
    _, d = enrolled(engine, 1)
    for _ in range(6):
        new = digest()
        assert rotate(engine, d, new).outcome == "rotated"
        d = new
    enrolled(engine, 2)  # will expire
    rec3, _ = enrolled(engine, 3)
    with engine.begin() as conn:
        R.revoke_client(conn, rec3.client_id, "logout", T0)
    with engine.begin() as conn:
        counts = R.purge(conn, T0 + timedelta(minutes=1), policy)
    assert counts == {"expired": 0, "deleted": 0}
    with engine.connect() as conn:
        retired = conn.execute(
            select(auth_refresh_tokens.c.generation).where(
                auth_refresh_tokens.c.state == "retired", auth_refresh_tokens.c.client_pk == 1
            )
        ).scalars()
        assert sorted(retired) == [1, 2, 3, 4, 5, 6]  # reuse of any of them stays detectable
    # client 1 keeps refreshing; client 2 goes idle and expires; client 3 ended long ago
    keep = T0 + timedelta(days=6)
    new = digest()
    rotate(engine, d, new, keep)
    with engine.begin() as conn:
        counts = R.purge(conn, T0 + timedelta(days=7, seconds=1), policy)
    assert counts["expired"] == 1
    assert counts["deleted"] == 1  # client 3, revoked more than 7 days ago
    with engine.connect() as conn:
        states = {c.client_id: c.state(T0 + timedelta(days=7, seconds=1), policy) for c in R.list_clients(conn)}
    assert states == {f"cli_{1:024x}": "active", f"cli_{2:024x}": "expired"}


# ------------------------------------------------------------------------------------------- validation
def corrupt(engine, statement: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("PRAGMA ignore_check_constraints = ON"))
        conn.execute(text(statement))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE auth_clients SET client_id = 'cli_not_hex'",
        "UPDATE auth_clients SET label = ' leading space'",
        "UPDATE auth_clients SET origin = 'javascript:alert(1)'",
        "UPDATE auth_clients SET origin = 'http://' || printf('%.300c', 'a')",
        "UPDATE auth_clients SET scopes = 'read,superuser'",
        "UPDATE auth_clients SET created_at = 'yesterday'",
        "UPDATE auth_clients SET refreshed_at = '2026-11-01T00:00:00.000000Z'",
        "UPDATE auth_clients SET refresh_generation = 0",
        "UPDATE auth_clients SET revoked_at = '2026-12-01T12:00:00.000000Z'",
        "UPDATE auth_clients SET revoked_at = '2026-12-01T12:00:00.000000Z', revoke_reason = 'bored'",
        "UPDATE auth_refresh_tokens SET state = 'retired'",
        "UPDATE auth_refresh_tokens SET token_hash = 'abc'",
        "INSERT INTO storage_metadata (name, value) VALUES ('credential_revision', 'x')",
    ],
)
def test_any_invalid_stored_row_makes_the_state_untrustworthy(engine, statement):
    enrolled(engine)
    if "INSERT INTO storage_metadata" in statement:
        corrupt(engine, "UPDATE storage_metadata SET value = 'x' WHERE name = 'credential_revision'")
    else:
        corrupt(engine, statement)
    with engine.connect() as conn, pytest.raises(R.CredentialStateInvalidError):
        R.load_state(conn)


def test_a_revoked_client_with_a_current_digest_is_invalid(engine):
    _rec, _ = enrolled(engine)
    with engine.begin() as conn:
        conn.execute(
            update(auth_clients).values(revoked_at=R.ts(T0), revoke_reason="logout")
        )  # the digest stays current
    with engine.connect() as conn, pytest.raises(R.CredentialStateInvalidError, match="exactly one"):
        R.load_state(conn)


def test_an_empty_state_is_valid(engine):
    with engine.connect() as conn:
        assert R.load_state(conn) == (0, [])


def test_the_revision_is_inserted_on_first_use(engine):
    with engine.begin() as conn:
        R.set_revision(conn, 7)
        R.set_revision(conn, 8)
        assert conn.execute(
            select(storage_metadata.c.value).where(storage_metadata.c.name == R.REVISION_KEY)
        ).all() == [("8",)]


# ---------------------------------------------------------------------------------------------- anchor
def test_the_anchor_round_trips_and_refuses_anything_else(tmp_path):
    anchor = R.CredentialAnchor(tmp_path / R.ANCHOR_NAME)
    assert anchor.read() is None
    anchor.write(5)
    assert anchor.read() == 5
    doc = json.loads((tmp_path / R.ANCHOR_NAME).read_text(encoding="utf-8"))
    assert doc == {"format": "auralis-credential-anchor", "version": 1, "revision": 5}
    for bad in (
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"format": "auralis-credential-anchor", "version": 1, "revision": -1}',
        b'{"format": "auralis-credential-anchor", "version": 1, "revision": true}',
        b'{"format": "auralis-credential-anchor", "version": 1, "revision": "5"}',
        b'{"format": "auralis-credential-anchor", "version": 2, "revision": 5}',
        b'{"format": "other", "version": 1, "revision": 5}',
        b'{"format": "auralis-credential-anchor", "version": 1, "revision": 5, "x": 1}',
    ):
        (tmp_path / R.ANCHOR_NAME).write_bytes(bad)
        with pytest.raises(R.AnchorInvalidError):
            anchor.read()


def reconcile(engine, anchor_revision, anchor_valid=True) -> R.Reconciliation:
    with engine.begin() as conn:
        return R.reconcile_with_anchor(conn, anchor_revision, anchor_valid=anchor_valid, now=T0)


def test_reconciliation_accepts_a_database_at_or_ahead_of_the_anchor(engine):
    assert reconcile(engine, None) == R.Reconciliation("consistent", (), 0)  # first start, nothing to protect
    enrolled(engine)
    assert reconcile(engine, 1).outcome == "consistent"
    assert reconcile(engine, 0).outcome == "consistent"  # crash between commit and anchor write


def test_an_older_database_than_the_anchor_revokes_every_client(engine):
    rec, d = enrolled(engine)
    result = reconcile(engine, 5)
    assert result.outcome == "rollback"
    assert result.revoked == (rec.client_id,)
    assert result.revision == 6
    with engine.connect() as conn:
        assert R.revision(conn) == 6
    assert rotate(engine, d, digest()).outcome == "revoked"


def test_a_missing_or_invalid_anchor_with_active_clients_revokes_them(engine):
    enrolled(engine)
    assert reconcile(engine, None).outcome == "unverified"
    enrolled(engine, 2)
    result = reconcile(engine, 99, anchor_valid=False)
    assert result.outcome == "unverified"
    assert result.revoked == (f"cli_{2:024x}",)
    assert result.revision == 4  # two enrolments and two revocations


def test_the_backend_writes_the_anchor_after_each_revision_change(tmp_path, engine):
    anchor = R.CredentialAnchor(tmp_path / R.ANCHOR_NAME)
    failures: list[int] = []
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor, lambda: failures.append(1))
    backend.run_sync(lambda conn: R.create_client(conn, record(), digest()))
    assert anchor.read() == 1
    backend.run_sync(R.list_clients)  # no change: not rewritten
    (tmp_path / R.ANCHOR_NAME).unlink()
    backend.run_sync(R.list_clients)
    assert anchor.read() is None
    (tmp_path / R.ANCHOR_NAME).mkdir()  # cannot be replaced: the change stays committed, the failure is reported
    backend.run_sync(lambda conn: R.create_client(conn, record(2), digest()))
    assert failures == [1]
    with engine.connect() as conn:
        assert len(R.list_clients(conn)) == 2


def test_the_backend_runs_jobs_on_its_runner(engine):
    ran: list[str] = []

    async def runner(fn):
        ran.append("runner")
        return fn()

    async def main() -> None:
        backend = R.CredentialBackend("persistent", engine.begin, runner, None)
        assert await backend.run(R.list_clients) == []
        assert ran == ["runner"]
        volatile = R.CredentialBackend("volatile", engine.begin, None, None)
        assert await volatile.run(R.list_clients) == []

    asyncio.run(main())


def test_a_job_failure_rolls_back_the_whole_change(engine):
    def half(conn):
        R.create_client(conn, record(), digest())
        raise RuntimeError("injected")

    backend = R.CredentialBackend("volatile", engine.begin, None, None)
    with pytest.raises(RuntimeError, match="injected"):
        backend.run_sync(half)
    with engine.connect() as conn:
        assert R.load_state(conn) == (0, [])


def test_the_schema_refuses_two_current_digests_for_one_client(engine):
    enrolled(engine)
    with engine.begin() as conn:
        pk = conn.execute(select(auth_clients.c.id)).scalar_one()
        with pytest.raises(Exception, match="UNIQUE"):
            conn.execute(
                insert(auth_refresh_tokens).values(
                    token_hash=digest(), client_pk=pk, generation=2, state="current", issued_at=R.ts(T0)
                )
            )


def test_an_anchor_write_failure_without_a_handler_keeps_the_committed_change(engine, tmp_path, monkeypatch):
    backend = R.CredentialBackend("persistent", engine.begin, None, R.CredentialAnchor(tmp_path / R.ANCHOR_NAME))
    monkeypatch.setattr(R.CredentialAnchor, "write", lambda self, value: (_ for _ in ()).throw(OSError("read-only")))
    backend.run_sync(lambda conn: R.set_revision(conn, 3))
    with engine.connect() as conn:
        assert R.revision(conn) == 3
    assert not (tmp_path / R.ANCHOR_NAME).exists()


# ------------------------------------------------------------------------------ bounded rotation, anchor
def test_a_family_holds_at_most_its_maximum_number_of_generations(engine):
    policy = AuthPolicy(max_refresh_generations=3)
    rec, d = enrolled(engine)
    for _ in range(2):
        new = digest()
        with engine.begin() as conn:
            assert R.rotate_refresh(conn, d, new, now=T0, policy=policy, origin=ORIGIN).outcome == "rotated"
        d = new
    with engine.begin() as conn:
        before = R.revision(conn)
        ended = R.rotate_refresh(conn, d, digest(), now=T0, policy=policy, origin=ORIGIN)
        assert R.revision(conn) == before + 1
        _, clients = R.load_state(conn)
        digests = conn.execute(select(auth_refresh_tokens.c.generation)).scalars().all()
    assert ended.outcome == "rotation_limit"
    assert ended.client is not None
    assert (ended.client.revoke_reason, clients[0].revoke_reason) == ("expired", "expired")
    assert sorted(digests) == [3]  # never more than the maximum while it lived; once ended, only the last
    assert rec.client_id == clients[0].client_id


@pytest.mark.parametrize("value", [1, 65537])
def test_the_number_of_generations_is_bounded(value):
    with pytest.raises(ValueError, match="generations"):
        AuthPolicy(max_refresh_generations=value)


class _Anchor(R.CredentialAnchor):
    def __init__(self, path, fail: bool = False) -> None:
        super().__init__(path)
        self.fail = fail
        self.written: list[int] = []

    def write(self, value: int) -> None:
        if self.fail:
            raise OSError("read-only")
        self.written.append(value)
        super().write(value)


def test_the_backend_retries_an_anchor_that_fell_behind(engine, tmp_path):
    anchor = _Anchor(tmp_path / R.ANCHOR_NAME, fail=True)
    failures: list[int] = []
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor, lambda: failures.append(1))
    backend.run_sync(R._bump)
    assert (backend.anchor_behind, failures) == (True, [1])
    assert backend.retry_anchor() is False
    anchor.fail = False
    backend.run_sync(lambda conn: None)  # no change, but the anchor is behind: written again
    assert (backend.anchor_behind, anchor.written) == (False, [1])
    assert backend.retry_anchor() is True
    assert anchor.written == [1]  # current: nothing more to write


def test_hold_ahead_puts_the_anchor_ahead_and_the_next_transaction_catches_up(engine, tmp_path):
    anchor = _Anchor(tmp_path / R.ANCHOR_NAME)
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor)
    backend.run_sync(R._bump)
    assert backend.last_revision == 1
    assert backend.hold_ahead("c1") is True
    assert anchor.read() == 2
    assert backend.hold_ahead("c1") is True  # already ahead: nothing written
    assert anchor.written == [1, 2]
    backend.run_sync(lambda conn: None, frozenset({"c1"}))  # carries it: raised to the anchor, nothing changed
    backend.recorded(["c1"])
    with engine.begin() as conn:
        assert R.revision(conn) == 2
    assert anchor.written == [1, 2, 2]
    backend.run_sync(R._bump)
    with engine.begin() as conn:
        assert R.revision(conn) == 3


def test_a_transaction_not_carrying_a_pending_revocation_puts_the_anchor_ahead_of_its_own_commit(engine, tmp_path):
    anchor = _Anchor(tmp_path / R.ANCHOR_NAME)
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor)
    backend.run_sync(R._bump)
    assert backend.hold_ahead("one") is True
    assert backend.hold_ahead("two") is True
    assert anchor.written == [1, 2]

    def bump_and_check(conn):
        R._bump(conn)
        assert anchor.read() == 2  # nothing written yet inside the job

    backend.run_sync(bump_and_check, frozenset({"one"}))  # commits revision 2, "two" still outstanding
    backend.recorded(["one"])
    with engine.begin() as conn:
        assert R.revision(conn) == 2
    assert anchor.written == [1, 2, 3]  # ahead of the commit, written before it; not lowered afterwards
    assert backend.held is True
    backend.run_sync(R.list_clients, frozenset({"two"}))  # carries the last one: raised to the anchor
    backend.recorded(["two"])
    with engine.begin() as conn:
        assert R.revision(conn) == 3
    assert anchor.written == [1, 2, 3, 3]
    assert backend.held is True


def test_a_hold_during_a_commit_is_measured_against_the_revision_being_committed(engine, tmp_path):
    anchor = _Anchor(tmp_path / R.ANCHOR_NAME)
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor)
    backend.run_sync(R._bump)

    seen: list[bool] = []

    def job(conn):
        R._bump(conn)  # revision 2 is about to be committed

    begin = backend._transaction

    @contextlib.contextmanager
    def transaction():
        with begin() as conn:
            yield conn
            # between the last statement and the commit: another revocation fails now
            seen.append(backend.hold_ahead("late"))

    backend._transaction = transaction
    backend.run_sync(job)
    assert seen == [True]
    with engine.begin() as conn:
        assert R.revision(conn) == 2
    assert anchor.read() == 3  # above the revision that was being committed, and not lowered by its anchor write


def test_a_hold_lost_with_the_anchor_is_reported_and_regained_when_it_works_again(engine, tmp_path):
    anchor = _Anchor(tmp_path / R.ANCHOR_NAME)
    backend = R.CredentialBackend("persistent", engine.begin, None, anchor)
    backend.run_sync(R._bump)
    assert backend.hold_ahead("one") is True
    anchor.fail = True
    assert backend.hold_ahead("two") is True  # still ahead: nothing to write
    backend.run_sync(R._bump, frozenset({"one"}))  # must put the anchor ahead for "two" and cannot
    backend.recorded(["one"])
    assert backend.held is False
    anchor.fail = False
    backend.run_sync(R.list_clients)  # carries nothing: the anchor is put ahead again
    assert backend.held is True
    backend.recorded(["two"])
    assert backend.held is True


def test_hold_ahead_without_a_writable_anchor_or_in_memory(engine, tmp_path):
    assert R.CredentialBackend("volatile", engine.begin, None, None).hold_ahead("c1") is True
    assert R.CredentialBackend("persistent", engine.begin, None, None).hold_ahead("c1") is False
    failing = R.CredentialBackend("persistent", engine.begin, None, _Anchor(tmp_path / R.ANCHOR_NAME, fail=True))
    assert failing.hold_ahead("c1") is False
    assert failing.floor == 0
