"""The authentication service: enrolment, sessions, access credentials, WebSocket tickets and revocation (ADR-B11).

Flow
    1. A browser page asks for an enrolment code (``request_enrolment_code``). The code is written to the gateway
       console only (the ``serve`` process's standard output, never a log), with the requesting origin, label,
       scopes and a short reference the page also shows, so the operator can tell their own request from another.
    2. The page exchanges the code (``enrol``): a new client with an access credential (returned in the body, kept
       in the page's memory) and a refresh credential (an HttpOnly cookie, set by the HTTP layer).
    3. Before the access credential expires the page renews it (``refresh``): the refresh credential is rotated on
       every use; presenting a rotated-out one revokes the client (theft is assumed).
    4. ``end_session`` (logout, only from the client's own origin) and ``revoke`` (administration) end a client;
       every credential and ticket of it stops working on the next request.

State
    Clients and refresh digests live in the credential store (``repository``), persistent or volatile. Access
    credentials, tickets and enrolment codes live only in memory, as digests with monotonic expiry: a restart ends
    them (refresh renews access). Everything in memory is bounded (``AuthPolicy``).

Concurrency
    Request handling runs on the event loop, so each in-memory step is atomic between awaits: a ticket or code is
    consumed with one ``dict.pop`` and can be consumed only once. Every change to the credential state (enrolment,
    refresh, logout, revocation, purge) holds one lock across its store transaction and the matching in-memory
    update, so concurrent changes are applied in one order in both. The unit is shielded from cancellation: a client
    that disconnects mid-request cannot leave the store and the memory disagreeing. Every unit is tracked until it
    ends, so that ``stop`` can wait for it.

Lifecycle
    ``start_*`` begins with empty memory (nothing of an earlier run is kept). ``stop`` first refuses every new
    operation (state ``stopping``), then waits, within its deadline, for the units already running (their store
    transactions still need the store's writer, which is stopped after authentication), records any revocation still
    pending, and only then clears the memory (state ``stopped``). What it could not complete is returned, so the
    process reports an incomplete shutdown; a unit that finishes later finds the run ended (``AuthUnavailableError``)
    and changes no memory.

Failure
    No credential state is ever accepted that was not validated. When the store is unavailable, invalid, or a write
    fails, the affected operations answer ``AuthUnavailableError`` (HTTP 503) and report nothing as done; there is no
    fallback to another store, no default identity and no bypass. Already issued access credentials keep working
    until they expire (at most 15 min) because checking them needs only memory.

    An administrative revocation removes the client from memory before its store transaction, so it is in force at
    once. If the transaction fails, the operation still answers 503 (not done) and the revocation stays *pending*: it
    is prepended to every later store transaction (any operation, the cleanup, or the stop), so the store records it
    with the first one that succeeds, and until then the client cannot be renewed (its refresh is such a
    transaction). Readiness reports ``revocation_pending``. Across a restart it is kept by the anchor
    (``CredentialBackend.hold_ahead``: the next start revokes every client). A transaction acknowledges only the
    pending revocations it carried; if another one is still outstanding when it commits, the backend has put the
    anchor ahead of that commit first. If the anchor cannot be written, readiness and the shutdown status say that a
    restart would undo it (readiness reads the backend's actual state, ``CredentialBackend.held``). Logout and the
    other changes alter memory only after their transaction has committed, so a failure leaves everything as it was.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, TypeVar

from sqlalchemy import Connection
from sqlalchemy.exc import DBAPIError

from ..ingestion.metrics import Counters
from ..ingestion.service import IngestionStoppedError
from ..observability import OperationalEvent, get_logger, log_event
from ..persistence.store import StorageError
from ..security.paths import UnsafeStoragePathError
from . import repository as repo
from .credentials import (
    DEFAULT_SCOPES,
    AuthPolicy,
    CredentialKind,
    Scope,
    credential_hash,
    generate,
    reference,
    well_formed,
)
from .policy import LOCAL_OPERATOR_ACCESS, Principal, RateClass
from .ratelimit import DEFAULT_LIMITS, Limit, RateLimiter

T = TypeVar("T")
_log = get_logger(__name__)

#: Where the enrolment code is shown: one call per code, the whole multi-line message. ``serve`` writes it to
#: standard output; tests capture it. It must never be a logger.
ConsoleSink = Callable[[str], None]

AuthState = Literal[
    "starting",
    "volatile",
    "persistent",
    "storage_unavailable",
    "credential_state_invalid",
    "stopping",
    "stopped",
]
#: States in which credentials are issued and accepted.
SERVING: Final = frozenset({"volatile", "persistent"})
#: States in which units already running may still use the store (``stopping``: draining).
DRAINING: Final = SERVING | {"stopping"}

#: Errors that mean the credential store could not be used for this operation.
PERSISTENCE_ERRORS: Final = (DBAPIError, StorageError, IngestionStoppedError, OSError, UnsafeStoragePathError)

COUNTER_NAMES: Final = (
    "enrolment_codes_issued",
    "enrolments",
    "enrolments_refused",
    "refreshes",
    "refreshes_refused",
    "refresh_reuse_detected",
    "clients_revoked",
    "revocations_deferred",
    "authentications_refused",
    "tickets_issued",
    "tickets_consumed",
    "tickets_refused",
    "rate_limited",
    "persistence_failures",
    "anchor_write_failures",
    "state_rollbacks",
)


# --------------------------------------------------------------------------------------------- outcomes
class AuthError(Exception):
    """Base of the expected refusals; ``reason`` is a stable, non-secret word (logged and tested, never shown with
    any credential)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AuthenticationFailedError(AuthError):
    """No valid credential (HTTP 401 ``unauthenticated``; WebSocket 4001)."""


class RefreshRefusedError(AuthError):
    """The refresh credential is not (or no longer) valid (401); the cookie is cleared."""


class EnrolmentRefusedError(AuthError):
    """The enrolment code is unknown, expired, used, or from another origin (401)."""


class OriginRefusedError(AuthError):
    """The request comes from an origin the credential is not bound to (403 ``forbidden``; WebSocket 4003)."""


class AuthLimitReachedError(AuthError):
    """A bound on outstanding credentials is reached. With ``retry_after_s`` it frees itself (429); without, an
    operator must act (409 ``conflict``: revoke a client)."""

    def __init__(self, reason: str, retry_after_s: float | None) -> None:
        super().__init__(reason)
        self.retry_after_s = retry_after_s


class AuthUnavailableError(AuthError):
    """Authentication cannot be served now (503 ``service_unavailable``); never a reason to let a request through."""


class ClientNotFoundError(AuthError):
    """No such client (404 ``not_found``)."""


# ---------------------------------------------------------------------------------------------- records
@dataclass(frozen=True)
class IssuedSession:
    """What an enrolment or refresh hands to the client. Never logged."""

    client: repo.ClientRecord
    access_token: str
    access_expires_at: datetime
    access_expires_in_s: int
    refresh_token: str
    #: The refresh credential stops working at the earlier of the idle and the absolute expiry.
    refresh_expires_at: datetime
    #: Seconds for the cookie's Max-Age: the remaining absolute lifetime (the idle limit is enforced server-side).
    refresh_cookie_max_age_s: int


@dataclass(frozen=True)
class CodeReceipt:
    code_ref: str
    expires_at: datetime


@dataclass(frozen=True)
class IssuedTicket:
    ticket: str
    expires_at: datetime


@dataclass(frozen=True)
class _Code:
    label: str
    scopes: frozenset[Scope]
    origin: str
    expires_mono: float


@dataclass(frozen=True)
class _Access:
    client_id: str
    expires_mono: float
    expires_at: datetime


@dataclass(frozen=True)
class _Ticket:
    client_id: str
    scopes: frozenset[Scope]
    origin: str
    expires_mono: float
    expires_at: datetime


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _nothing(_conn: Connection) -> None:
    """A transaction that only records the pending revocations (``AuthService.stop``)."""


def _apply_pending(conn: Connection, pending: Mapping[str, datetime]) -> None:
    for client_id, asked in pending.items():
        repo.revoke_client(conn, client_id, "admin_revocation", asked)


def _consume_result(task: asyncio.Future[Any]) -> None:
    """Retrieve the outcome of a shielded unit whose caller went away, so it is not reported as unretrieved."""
    if not task.cancelled():
        task.exception()


def console_message(
    code: str, *, code_ref: str, label: str, origin: str, scopes: Iterable[Scope], expires: datetime
) -> str:
    """The text written to the gateway console for one enrolment code."""
    return (
        "\n"
        "AURALIS enrolment request\n"
        f"  from page   : {origin}\n"
        f"  label       : {label}\n"
        f"  scopes      : {', '.join(sorted(s.value for s in scopes))}\n"
        f"  reference   : {code_ref} (the requesting page shows the same reference)\n"
        f"  expires     : {expires.strftime('%Y-%m-%d %H:%M:%S')} UTC (single use)\n"
        f"  code        : {code}\n"
        "Enter the code only into the page that shows this reference. Ignore requests you did not make.\n"
    )


class AuthService:
    def __init__(
        self,
        *,
        allowed_origins: Iterable[str],
        policy: AuthPolicy | None = None,
        console: ConsoleSink | None = None,
        utc_now: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        limits: Mapping[RateClass, Limit] = DEFAULT_LIMITS,
    ) -> None:
        self.policy = policy or AuthPolicy()
        self.allowed_origins: frozenset[str] = frozenset(allowed_origins)
        self._console = console
        self._utc_now = utc_now
        self._mono = monotonic
        self.limiter = RateLimiter(monotonic, limits, max_keys=2 * self.policy.max_clients + 8)
        self.counters = Counters(COUNTER_NAMES)
        self.state: AuthState = "starting"
        #: The last store operation failed (readiness reports it; the next success clears it).
        self.persistence_failing = False
        self._backend: repo.CredentialBackend | None = None
        self._lock = asyncio.Lock()
        self._clients: dict[str, repo.ClientRecord] = {}
        self._access: dict[str, _Access] = {}
        self._access_by_client: dict[str, deque[str]] = {}
        self._tickets: dict[str, _Ticket] = {}
        self._codes: dict[str, _Code] = {}
        #: Administrative revocations applied to memory that the store has not recorded: client id -> time asked.
        #: Only clients that were active become pending, so at most ``max_clients``.
        self._pending: dict[str, datetime] = {}
        #: State-changing units running (shielded from request cancellation), awaited by ``stop``.
        self._inflight: set[asyncio.Future[Any]] = set()
        #: Incremented by every start and stop: a unit that outlives its run changes no memory of the next one.
        self._epoch = 0

    # -------------------------------------------------------------------------------------- lifecycle
    @property
    def mode(self) -> str | None:
        return None if self._backend is None else self._backend.mode

    async def start_volatile(self) -> None:
        """Storage disabled: credential state in memory only (a restart revokes every client)."""
        engine = repo.volatile_engine()
        backend = repo.CredentialBackend("volatile", engine.begin, None, None)
        await self._start(backend, None)

    async def start_persistent(
        self,
        transaction: Callable[[], Any],
        runner: Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]],
        anchor: repo.CredentialAnchor,
        distrusted: Callable[[Connection], None] | None = None,
    ) -> None:
        """Storage enabled: credential state in the encrypted store, every change on the store's writer.
        ``distrusted`` is called in the start-up transaction when the anchor does not confirm that this database is the
        latest one: what else it holds may be as old as the credentials."""
        backend = repo.CredentialBackend("persistent", transaction, runner, anchor, self._anchor_failed)
        await self._start(backend, runner, distrusted)

    def mark_unavailable(self, detail: str) -> None:
        """Storage is enabled but the store cannot be used: authentication is unavailable (no fallback)."""
        self.state = "storage_unavailable"
        log_event(_log, OperationalEvent.AUTH_UNAVAILABLE, logging.ERROR, state=self.state, code=detail)

    async def _start(
        self,
        backend: repo.CredentialBackend,
        runner: Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]] | None,
        distrusted: Callable[[Connection], None] | None = None,
    ) -> None:
        now = self._utc_now()
        self._lock = asyncio.Lock()  # a restarted application runs on a new event loop
        self._epoch += 1
        self._inflight = set()
        self._forget_everything()  # nothing of an earlier run survives into this one
        self.persistence_failing = False
        pending = dict(self._pending)

        def job() -> tuple[repo.Reconciliation, list[repo.ClientRecord]]:
            anchor_revision: int | None = None
            anchor_valid = True
            if backend.anchor is not None:
                try:
                    anchor_revision = backend.anchor.read()
                except (repo.AnchorInvalidError, UnsafeStoragePathError):
                    anchor_valid = False

            def reconcile(conn: Connection) -> tuple[repo.Reconciliation, list[repo.ClientRecord], int]:
                repo.load_state(conn)  # validate before anything is changed
                before = repo.revision(conn)
                _apply_pending(conn, pending)  # a revocation an earlier run of this process could not record
                outcome = repo.reconcile_with_anchor(conn, anchor_revision, anchor_valid=anchor_valid, now=now)
                if distrusted is not None and (outcome.outcome != "consistent" or anchor_revision is None):
                    distrusted(conn)
                return outcome, repo.load_state(conn)[1], before

            outcome, records, before = backend.run_sync(reconcile)
            # A changed revision was written to the anchor by run_sync (or its failure reported); otherwise the anchor
            # may still be missing, invalid or behind, and is brought up to date here.
            unchanged = outcome.revision == before
            if backend.anchor is not None and unchanged and (not anchor_valid or anchor_revision != outcome.revision):
                backend.write_anchor(outcome.revision)
            return outcome, records

        try:
            outcome, records = await (runner(job) if runner is not None else asyncio.to_thread(job))
        except repo.CredentialStateInvalidError:
            self.state = "credential_state_invalid"
            log_event(_log, OperationalEvent.AUTH_UNAVAILABLE, logging.ERROR, state=self.state, mode=backend.mode)
            return
        except PERSISTENCE_ERRORS as e:
            self.state = "storage_unavailable"
            log_event(
                _log,
                OperationalEvent.AUTH_UNAVAILABLE,
                logging.ERROR,
                state=self.state,
                mode=backend.mode,
                exception_type=type(e).__name__,
            )
            return
        self._backend = backend
        self._pending.clear()  # recorded by the start-up transaction
        if outcome.outcome != "consistent":
            self.counters.add("state_rollbacks")
            log_event(
                _log,
                OperationalEvent.AUTH_STATE_ROLLBACK_DETECTED,
                logging.WARNING,
                outcome=outcome.outcome,
                revoked_clients=len(outcome.revoked),
            )
        self._clients = {r.client_id: r for r in records if r.state(now, self.policy) == "active"}
        self.state = "persistent" if backend.mode == "persistent" else "volatile"
        log_event(_log, OperationalEvent.AUTH_READY, mode=backend.mode, active_clients=len(self._clients))

    async def stop(self, timeout_s: float = 10.0) -> list[str]:
        """Stop serving (module docstring: lifecycle). Returns what could not be completed within ``timeout_s``
        (empty after a complete stop)."""
        if self.state == "stopped":
            return []
        backend = self._backend if self.state in SERVING else None
        self.state = "stopping"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        unfinished: list[str] = []
        running = set(self._inflight)
        if running:
            _, still = await asyncio.wait(running, timeout=timeout_s)
            if still:
                unfinished.append(f"authentication: {len(still)} operation(s) still running")
        if backend is not None and self._pending and not unfinished:
            with contextlib.suppress(AuthUnavailableError, TimeoutError):
                await asyncio.wait_for(self._db(_nothing), max(0.0, deadline - loop.time()))
        if self._pending:
            unfinished.append("authentication: revocation not recorded")
        if backend is not None:
            backend.retry_anchor()  # a clean stop leaves the anchor current when it can
        self._epoch += 1
        self._forget_everything()
        self.state = "stopped"
        log_event(
            _log,
            OperationalEvent.AUTH_STOPPED,
            logging.WARNING if unfinished else logging.INFO,
            unfinished=len(unfinished),
            revocations_pending=len(self._pending),
        )
        return unfinished

    def _anchor_failed(self) -> None:
        self.counters.add("anchor_write_failures")
        log_event(_log, OperationalEvent.AUTH_ANCHOR_WRITE_FAILED, logging.WARNING)

    def readiness(self) -> tuple[bool, str, str]:
        """(ready, detail, state) for the ``authentication`` component."""
        if self.state == "volatile":
            detail = "credentials in memory only (storage disabled): a restart revokes every client"
        elif self.state == "persistent":
            detail = "credential state in the encrypted store"
        else:
            return self._not_serving_readiness()
        if self._pending:
            held = (
                "the anchor makes a restart revoke every client"
                if self._pending_held()
                else "a restart would undo it (the anchor could not be written)"
            )
            return (
                False,
                f"{len(self._pending)} revocation(s) in force in memory but not recorded in the store; retried with "
                f"the next store operation; {held}",
                "revocation_pending",
            )
        if self.persistence_failing:
            return False, "the last credential-store operation failed; retried on next use", "persistence_failed"
        if self._backend is not None and self._backend.anchor_behind:
            return (
                True,
                f"{detail}; the rollback anchor could not be written: rollback detection of an unexpected database "
                "replacement is weaker until it is (retried with every store operation)",
                "anchor_stale",
            )
        return True, detail, self.state

    def _not_serving_readiness(self) -> tuple[bool, str, str]:
        if self.state == "starting":
            return False, "starting", "initializing"
        if self.state in ("stopping", "stopped"):
            return False, self.state, self.state
        if self.state == "credential_state_invalid":
            return False, "stored credential state failed validation; run auth-reset", self.state
        return False, "the credential store is not available; nothing is accepted", self.state

    def _require_serving(self) -> repo.CredentialBackend:
        if self.state not in SERVING or self._backend is None:
            raise AuthUnavailableError(self.state)
        return self._backend

    async def _db(self, job: Callable[[Connection], T]) -> T:
        """Run ``job`` in one store transaction, after the pending revocations (recorded by the same transaction).
        Allowed while stopping: the units already running are drained."""
        if self.state not in DRAINING or self._backend is None:
            raise AuthUnavailableError(self.state)
        backend = self._backend
        pending = dict(self._pending)

        def unit(conn: Connection) -> T:
            _apply_pending(conn, pending)
            return job(conn)

        try:
            result = await backend.run(unit, frozenset(pending))
        except repo.CredentialStateInvalidError:
            self.state = "credential_state_invalid"
            self._forget_everything()
            log_event(_log, OperationalEvent.AUTH_UNAVAILABLE, logging.ERROR, state=self.state)
            raise AuthUnavailableError(self.state) from None
        except PERSISTENCE_ERRORS as e:
            self.persistence_failing = True
            self.counters.add("persistence_failures")
            log_event(_log, OperationalEvent.AUTH_PERSISTENCE_FAILED, logging.ERROR, exception_type=type(e).__name__)
            raise AuthUnavailableError("persistence_failed") from None
        self.persistence_failing = False
        self._recorded(backend, pending)
        return result

    def _pending_held(self) -> bool:
        """A restart can no longer undo the pending revocations (anchor ahead of the database, or volatile state)."""
        return self._backend is not None and self._backend.held

    def _recorded(self, backend: repo.CredentialBackend, pending: Mapping[str, datetime]) -> None:
        """The store has recorded these pending revocations (only these: a revocation of the same client asked again
        later stays pending, and so does its protection)."""
        done = [client_id for client_id, asked in pending.items() if self._pending.get(client_id) == asked]
        backend.recorded(done)
        for client_id in done:
            del self._pending[client_id]
            self.counters.add("revocations_deferred")
            self.counters.add("clients_revoked")
            log_event(
                _log,
                OperationalEvent.AUTH_CLIENT_REVOKED,
                client=client_id,
                reason="admin_revocation",
                deferred=True,
            )

    def _defer_revocation(self, backend: repo.CredentialBackend, client_id: str, asked: datetime) -> None:
        """The store did not record a revocation already applied to memory: keep it pending (module docstring)."""
        self._pending[client_id] = asked
        backend.hold_ahead(client_id)
        log_event(
            _log,
            OperationalEvent.AUTH_REVOCATION_PENDING,
            logging.WARNING,
            client=client_id,
            survives_restart=self._pending_held(),
        )

    def _check_run(self, epoch: int) -> None:
        """A unit that outlived its run (the stop's deadline passed) must not change the memory of a later state."""
        if epoch != self._epoch:
            raise AuthUnavailableError("stopped")

    async def _shielded(self, coro: Coroutine[Any, Any, T]) -> T:
        """Run a state-changing unit to completion even if the request is cancelled meanwhile; ``stop`` waits for
        it."""
        task = asyncio.ensure_future(coro)
        self._inflight.add(task)
        task.add_done_callback(self._unit_done)
        return await asyncio.shield(task)

    def _unit_done(self, task: asyncio.Future[Any]) -> None:
        self._inflight.discard(task)
        _consume_result(task)

    # ---------------------------------------------------------------------------------------- memory
    def _expire_memory(self) -> int:
        now = self._mono()
        removed = 0
        for d in [d for d, c in self._codes.items() if now >= c.expires_mono]:
            del self._codes[d]
            removed += 1
        for d in [d for d, t in self._tickets.items() if now >= t.expires_mono]:
            del self._tickets[d]
            removed += 1
        for d in [d for d, a in self._access.items() if now >= a.expires_mono]:
            a = self._access.pop(d)
            dq = self._access_by_client.get(a.client_id)
            if dq is not None:
                dq.remove(d)
                if not dq:
                    del self._access_by_client[a.client_id]
            removed += 1
        return removed

    def _forget_client(self, client_id: str) -> None:
        """Every credential of the client stops working now (memory)."""
        self._clients.pop(client_id, None)
        for d in self._access_by_client.pop(client_id, ()):
            self._access.pop(d, None)
        for d in [d for d, t in self._tickets.items() if t.client_id == client_id]:
            del self._tickets[d]
        self.limiter.forget(client_id)

    def _forget_everything(self) -> None:
        for client_id in list(self._clients):
            self._forget_client(client_id)
        self._access.clear()
        self._access_by_client.clear()
        self._tickets.clear()
        self._codes.clear()

    def _active_clients(self, now: datetime) -> int:
        return sum(1 for c in self._clients.values() if c.state(now, self.policy) == "active")

    def _issue_session(self, client: repo.ClientRecord, refresh_token: str, now: datetime) -> IssuedSession:
        remaining = int((client.absolute_expires_at - now).total_seconds())
        ttl = max(1, min(self.policy.access_ttl_s, remaining))
        token = generate(CredentialKind.ACCESS)
        digest = credential_hash(token)
        dq = self._access_by_client.setdefault(client.client_id, deque())
        while len(dq) >= self.policy.max_access_per_client:
            self._access.pop(dq.popleft(), None)
        dq.append(digest)
        expires_at = now + timedelta(seconds=ttl)
        self._access[digest] = _Access(client.client_id, self._mono() + ttl, expires_at)
        return IssuedSession(
            client=client,
            access_token=token,
            access_expires_at=expires_at,
            access_expires_in_s=ttl,
            refresh_token=refresh_token,
            refresh_expires_at=client.idle_expires_at(self.policy),
            refresh_cookie_max_age_s=max(1, remaining),
        )

    # ------------------------------------------------------------------------------------- enrolment
    def request_enrolment_code(self, label: str, scopes: frozenset[Scope] | None, origin: str) -> CodeReceipt:
        """Show a new one-time enrolment code on the gateway console. ``scopes`` None means the default scopes
        (never ``admin``)."""
        self._require_serving()
        if origin not in self.allowed_origins:
            raise OriginRefusedError("origin_not_allowed")
        if not repo.CLIENT_LABEL.fullmatch(label):
            raise EnrolmentRefusedError("label_invalid")
        granted = DEFAULT_SCOPES if scopes is None else scopes
        if not granted:
            raise EnrolmentRefusedError("scopes_empty")
        if self._console is None:
            raise AuthUnavailableError("console_unavailable")
        self._expire_memory()
        if len(self._codes) >= self.policy.max_enrolment_codes:
            soonest = min(c.expires_mono for c in self._codes.values())
            raise AuthLimitReachedError("enrolment_codes_outstanding", max(0.0, soonest - self._mono()))
        code = generate(CredentialKind.ENROLMENT)
        digest = credential_hash(code)
        ttl = self.policy.enrolment_code_ttl_s
        expires_at = self._utc_now() + timedelta(seconds=ttl)
        code_ref = reference(digest)
        try:
            self._console(
                console_message(code, code_ref=code_ref, label=label, origin=origin, scopes=granted, expires=expires_at)
            )
        except Exception:  # noqa: BLE001 - a code nobody can see must not exist
            raise AuthUnavailableError("console_unavailable") from None
        self._codes[digest] = _Code(label, frozenset(granted), origin, self._mono() + ttl)
        self.counters.add("enrolment_codes_issued")
        log_event(
            _log,
            OperationalEvent.AUTH_ENROLMENT_CODE_ISSUED,
            code_ref=code_ref,
            origin=origin,
            scopes=sorted(s.value for s in granted),
        )
        return CodeReceipt(code_ref, expires_at)

    async def enrol(self, code: str, origin: str) -> IssuedSession:
        """Exchange a one-time enrolment code for a new client's first credentials."""
        self._require_serving()
        if not well_formed(CredentialKind.ENROLMENT, code):
            self.counters.add("enrolments_refused")
            raise EnrolmentRefusedError("malformed")
        return await self._shielded(self._enrol(credential_hash(code), origin))

    async def _enrol(self, digest: str, origin: str) -> IssuedSession:
        async with self._lock:
            epoch = self._epoch
            self._expire_memory()
            entry = self._codes.get(digest)
            if entry is None:
                self.counters.add("enrolments_refused")
                raise EnrolmentRefusedError("unknown_or_expired")
            if entry.origin != origin:
                del self._codes[digest]  # a code presented by another page is spent
                self.counters.add("enrolments_refused")
                raise EnrolmentRefusedError("origin_mismatch")
            now = self._utc_now()
            if self._active_clients(now) >= self.policy.max_clients:
                raise AuthLimitReachedError("client_limit", None)
            del self._codes[digest]
            client = repo.ClientRecord(
                client_id=f"cli_{secrets.token_hex(12)}",
                label=entry.label,
                scopes=entry.scopes,
                origin=entry.origin,
                created_at=now,
                refreshed_at=now,
                absolute_expires_at=now + timedelta(seconds=self.policy.refresh_absolute_ttl_s),
                generation=1,
            )
            refresh = generate(CredentialKind.REFRESH)
            refresh_digest = credential_hash(refresh)
            await self._db(lambda conn: repo.create_client(conn, client, refresh_digest))
            self._check_run(epoch)
            self._clients[client.client_id] = client
            issued = self._issue_session(client, refresh, now)
        self.counters.add("enrolments")
        log_event(
            _log,
            OperationalEvent.AUTH_CLIENT_ENROLLED,
            client=client.client_id,
            code_ref=reference(digest),
            origin=origin,
            scopes=sorted(s.value for s in client.scopes),
        )
        return issued

    # --------------------------------------------------------------------------------------- refresh
    async def refresh(self, refresh_token: str | None, origin: str) -> IssuedSession:
        """Rotate the refresh credential and issue a new access credential."""
        self._require_serving()
        if refresh_token is None or not well_formed(CredentialKind.REFRESH, refresh_token):
            self.counters.add("refreshes_refused")
            raise RefreshRefusedError("missing" if refresh_token is None else "malformed")
        return await self._shielded(self._refresh(credential_hash(refresh_token), origin))

    async def _refresh(self, presented: str, origin: str) -> IssuedSession:
        async with self._lock:
            epoch = self._epoch
            now = self._utc_now()
            new = generate(CredentialKind.REFRESH)
            new_digest = credential_hash(new)
            policy = self.policy
            rot = await self._db(
                lambda conn: repo.rotate_refresh(conn, presented, new_digest, now=now, policy=policy, origin=origin)
            )
            self._check_run(epoch)
            if rot.outcome == "rotated" and rot.client is not None:
                self._clients[rot.client.client_id] = rot.client
                issued = self._issue_session(rot.client, new, now)
                self.counters.add("refreshes")
                log_event(
                    _log,
                    OperationalEvent.AUTH_SESSION_REFRESHED,
                    logging.DEBUG,
                    client=rot.client.client_id,
                    generation=rot.client.generation,
                )
                return issued
            self.counters.add("refreshes_refused")
            if rot.outcome == "origin_mismatch":
                raise OriginRefusedError("origin_mismatch")
            if rot.outcome == "time_uncertain":
                raise AuthUnavailableError("clock_uncertain")
            if rot.client is not None:
                self._forget_client(rot.client.client_id)
            if rot.outcome == "reused" and rot.client is not None:
                self.counters.add("refresh_reuse_detected")
                self.counters.add("clients_revoked")
                log_event(
                    _log, OperationalEvent.AUTH_REFRESH_REUSE_DETECTED, logging.WARNING, client=rot.client.client_id
                )
            elif rot.outcome in ("expired", "rotation_limit") and rot.client is not None:
                log_event(_log, OperationalEvent.AUTH_CLIENT_REVOKED, client=rot.client.client_id, reason=rot.outcome)
            raise RefreshRefusedError(rot.outcome)

    # -------------------------------------------------------------------------------- logout, revoke
    async def end_session(self, refresh_token: str | None, origin: str) -> bool:
        """Logout: revoke the client of the refresh credential, from the client's own origin only
        (``OriginRefusedError`` otherwise, nothing changes). Idempotent; True when a client was revoked."""
        if refresh_token is None or not well_formed(CredentialKind.REFRESH, refresh_token):
            return False  # nothing to end
        self._require_serving()
        return await self._shielded(self._end_session(credential_hash(refresh_token), origin))

    async def _end_session(self, presented: str, origin: str) -> bool:
        async with self._lock:
            epoch = self._epoch
            now = self._utc_now()
            result = await self._db(lambda conn: repo.revoke_by_refresh(conn, presented, now, origin))
            self._check_run(epoch)
            if result.outcome == "origin_mismatch":
                raise OriginRefusedError("origin_mismatch")
            if result.client is None or result.outcome not in ("logout", "refresh_reuse"):
                return False
            self._forget_client(result.client.client_id)
        client_id = result.client.client_id
        self.counters.add("clients_revoked")
        if result.outcome == "refresh_reuse":
            self.counters.add("refresh_reuse_detected")
            log_event(_log, OperationalEvent.AUTH_REFRESH_REUSE_DETECTED, logging.WARNING, client=client_id)
        log_event(_log, OperationalEvent.AUTH_CLIENT_REVOKED, client=client_id, reason=result.outcome)
        return True

    async def revoke(self, client_id: str, by: Principal) -> repo.ClientRecord:
        """Administrative revocation of a client (idempotent)."""
        backend = self._require_serving()
        if not repo.CLIENT_ID.fullmatch(client_id):
            raise ClientNotFoundError("unknown_client")
        return await self._shielded(self._revoke(client_id, by, backend))

    async def _revoke(self, client_id: str, by: Principal, backend: repo.CredentialBackend) -> repo.ClientRecord:
        async with self._lock:
            was_active = client_id in self._clients
            self._forget_client(client_id)  # before the store: in force at once, even if the store fails
            now = self._utc_now()
            try:
                rec = await self._db(lambda conn: repo.revoke_client(conn, client_id, "admin_revocation", now))
            except AuthUnavailableError as e:
                if was_active and e.reason == "persistence_failed":
                    self._defer_revocation(backend, client_id, now)
                raise
        if rec is None:
            raise ClientNotFoundError("unknown_client")
        self.counters.add("clients_revoked")
        log_event(
            _log, OperationalEvent.AUTH_CLIENT_REVOKED, client=client_id, reason="admin_revocation", by=by.client_id
        )
        return rec

    async def list_clients(self) -> list[repo.ClientRecord]:
        return await self._db(repo.list_clients)

    def client_state(self, rec: repo.ClientRecord) -> repo.ClientState:
        return rec.state(self._utc_now(), self.policy)

    # ------------------------------------------------------------------------------ access credentials
    def authenticate(self, access_token: str | None) -> Principal:
        """The principal of a bearer access credential (memory only; no store access)."""
        if self.state not in SERVING:
            raise AuthUnavailableError(self.state)
        if access_token is None or not well_formed(CredentialKind.ACCESS, access_token):
            raise AuthenticationFailedError("missing" if access_token is None else "malformed")
        digest = credential_hash(access_token)
        entry = self._access.get(digest)
        if entry is None:
            raise AuthenticationFailedError("unknown")
        if self._mono() >= entry.expires_mono:
            self._drop_access(digest, entry)
            raise AuthenticationFailedError("expired")
        client = self._clients.get(entry.client_id)
        if client is None:  # pragma: no cover - forgetting a client removes its access credentials
            self._drop_access(digest, entry)
            raise AuthenticationFailedError("revoked")
        return Principal(client.client_id, client.scopes, client.origin, LOCAL_OPERATOR_ACCESS, entry.expires_at)

    def _drop_access(self, digest: str, entry: _Access) -> None:
        self._access.pop(digest, None)
        dq = self._access_by_client.get(entry.client_id)
        if dq is not None and digest in dq:
            dq.remove(digest)

    def require_active(self, principal: Principal) -> None:
        """Re-check, at any later point of a long operation, that the principal's client was not revoked."""
        if self.state not in SERVING or principal.client_id not in self._clients:
            raise AuthenticationFailedError("revoked")

    # ----------------------------------------------------------------------------------------- tickets
    def issue_ticket(self, principal: Principal) -> IssuedTicket:
        """A single-use WebSocket ticket bound to the principal, its scopes and its origin (30 s)."""
        self.require_active(principal)
        self._expire_memory()
        if len(self._tickets) >= self.policy.max_tickets:
            soonest = min(t.expires_mono for t in self._tickets.values())
            raise AuthLimitReachedError("tickets_outstanding", max(0.0, soonest - self._mono()))
        ticket = generate(CredentialKind.TICKET)
        ttl = self.policy.ticket_ttl_s
        expires_at = self._utc_now() + timedelta(seconds=ttl)
        self._tickets[credential_hash(ticket)] = _Ticket(
            principal.client_id, principal.scopes, principal.origin, self._mono() + ttl, expires_at
        )
        self.counters.add("tickets_issued")
        log_event(_log, OperationalEvent.AUTH_TICKET_ISSUED, logging.DEBUG, client=principal.client_id)
        return IssuedTicket(ticket, expires_at)

    def consume_ticket(self, ticket: str | None, origin: str | None) -> Principal:
        """Admit a WebSocket upgrade: the ticket is spent whatever the outcome (single use, atomic)."""
        if self.state not in SERVING:
            raise AuthUnavailableError(self.state)
        if ticket is None or not well_formed(CredentialKind.TICKET, ticket):
            self.counters.add("tickets_refused")
            raise AuthenticationFailedError("missing" if ticket is None else "malformed")
        entry = self._tickets.pop(credential_hash(ticket), None)
        if entry is None:
            self.counters.add("tickets_refused")
            raise AuthenticationFailedError("unknown_or_used")
        if self._mono() >= entry.expires_mono:
            self.counters.add("tickets_refused")
            raise AuthenticationFailedError("expired")
        if origin != entry.origin:
            self.counters.add("tickets_refused")
            raise OriginRefusedError("origin_mismatch")
        client = self._clients.get(entry.client_id)
        if client is None:  # pragma: no cover - forgetting a client removes its tickets
            self.counters.add("tickets_refused")
            raise AuthenticationFailedError("revoked")
        self.counters.add("tickets_consumed")
        log_event(_log, OperationalEvent.AUTH_TICKET_CONSUMED, logging.DEBUG, client=client.client_id)
        return Principal(client.client_id, entry.scopes, entry.origin, LOCAL_OPERATOR_ACCESS, entry.expires_at)

    # ----------------------------------------------------------------------------------------- cleanup
    async def cleanup(self) -> dict[str, int]:
        """Drop expired in-memory credentials and purge the stored state (clients past their lifetime are marked
        expired, which keeps only their last digest; clients that ended longer ago than the retention period are
        deleted with it)."""
        removed = self._expire_memory()
        result = {"memory_expired": removed}
        if self.state not in SERVING:
            return result
        result.update(await self._shielded(self._purge()))
        if any(result.values()):
            log_event(_log, OperationalEvent.AUTH_CLEANUP, logging.DEBUG, counts=result)
        return result

    async def _purge(self) -> dict[str, int]:
        async with self._lock:
            epoch = self._epoch
            now = self._utc_now()
            counts = await self._db(lambda conn: repo.purge(conn, now, self.policy))
            self._check_run(epoch)
            for client_id in [c for c, r in self._clients.items() if r.state(now, self.policy) != "active"]:
                self._forget_client(client_id)
        return counts

    async def run_cleanup(self) -> None:
        """Supervised background loop."""
        while True:
            await asyncio.sleep(self.policy.cleanup_interval_s)
            try:
                await self.cleanup()
            except AuthUnavailableError:
                continue  # recorded by _db; retried at the next interval

    def outstanding(self) -> dict[str, int]:
        """Sizes of the in-memory state (bounded; for tests and diagnostics: counts only)."""
        return {
            "clients": len(self._clients),
            "access": len(self._access),
            "tickets": len(self._tickets),
            "enrolment_codes": len(self._codes),
            "rate_buckets": self.limiter.size(),
            "revocations_pending": len(self._pending),
            "in_flight": len(self._inflight),
        }
