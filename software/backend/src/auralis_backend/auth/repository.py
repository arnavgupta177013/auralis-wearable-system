"""Credential state: enrolled clients and their refresh-credential families, kept in the gateway store.

Storage (``persistence/schema.py``, migration ``0002_authentication``)
    ``auth_clients``: one row per enrolment. A client *is* one refresh-credential family: revoking a client ends the
    family, and a new enrolment is a new client. ``auth_refresh_tokens``: the digest of every refresh credential the
    family was issued (``current`` or ``retired``); exactly one is current while the client is active (a partial
    unique index enforces at most one). Only digests are stored (``credentials.credential_hash``). Every digest of
    a family is kept while the family lives, so a rotated-out credential is detected as a reuse at any point of the
    family's life; the number of generations is bounded (``AuthPolicy.max_refresh_generations``). An ended family
    keeps only its last digest until ``purge`` deletes it after a retention period (bounded state, below).

Backends
    *Persistent* (storage enabled): the encrypted store, every change on its single writer thread
    (``IngestionService.call_writer``) in one transaction. *Volatile* (storage disabled): the same tables in an
    in-memory SQLite database that never touches the disk; a restart revokes every credential. When storage is
    enabled but the store cannot be used, there is no fallback: authentication is unavailable (fail closed).

Revision and rollback
    ``storage_metadata.credential_revision`` counts every change that ends or replaces a credential (enrolment,
    rotation, revocation). After each committed change the persistent backend writes the revision to
    ``auth-anchor.json`` beside the database. At start-up a database whose revision is below the anchor's is older
    than the state the gateway last committed or promised (a copied file, a rolled-back disk image, or a database
    that missed a revocation, see below): every client in it is revoked (``state_rollback``). An unreadable anchor, or
    a missing one while clients are active, cannot prove the opposite and revokes them too (``state_unverified``).

    * Crash between the commit and the anchor write: the anchor is behind the database, which is accepted (the
      database is newer); the reverse order would revoke everything on a crash.
    * Anchor write failed: the same, and the backend retries the write with every later transaction until it
      succeeds (``anchor_behind``, reported in readiness). Until then rollback detection of an *unexpected*
      replacement of the database is weaker; a *supported* restoration (``storage-restore``) does not depend on the
      anchor, because the restore revokes every client of the restored copy itself (``persistence/store.py``).
    * Revocation the store did not record (the transaction failed): ``hold_ahead`` writes the anchor one revision
      ahead of the database, and the next transaction that succeeds carries the revocation and raises the revision
      to that value. A start in between finds the database behind the anchor and revokes every client (fail
      closed). A transaction that does not carry every outstanding one (it began before the last of them failed)
      first puts the anchor ahead of its own commit, so recording one never removes the protection of another.
      When the anchor cannot be written either, nothing durable records the revocation; the service reports that
      (readiness, shutdown status) and never claims it.
    * Not detected: the database and the anchor rolled back together (a restored image of the whole storage
      directory), or files changed by someone with the user's privileges.

Bounded state
    A family that has not ended keeps every digest it was issued (reuse detection over its whole life), at most
    ``max_refresh_generations``; at most ``max_clients`` families are active. A family that ends (logout, reuse,
    revocation, expiry, generation cap, rollback) keeps only its last digest; ``purge`` deletes the client and that
    digest once ``ended_client_retention_s`` has passed. How many ended clients are retained is bounded by how fast
    clients can be enrolled (the enrolment-code rate limit) over the retention period.

Integrity
    Every row is validated when the state is loaded. A row that does not satisfy the invariants (identifier and
    label patterns, scopes, origin, timestamps, exactly one current refresh digest per active client) makes the whole
    state untrustworthy: ``CredentialStateInvalidError`` (authentication unavailable until ``auth-reset``). Nothing is
    repaired automatically.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal, TypeVar

from sqlalchemy import Connection, Engine, create_engine, delete, event, func, insert, select, update
from sqlalchemy.pool import StaticPool

from ..persistence.schema import auth_clients, auth_refresh_tokens, storage_metadata
from ..security.paths import UnsafeStoragePathError, atomic_write_bytes, check_file
from .credentials import AuthPolicy, Scope

T = TypeVar("T")

REVOKE_REASONS: Final = (
    "logout",
    "refresh_reuse",
    "admin_revocation",
    "expired",
    "state_rollback",
    "state_unverified",
)
RevokeReason = Literal["logout", "refresh_reuse", "admin_revocation", "expired", "state_rollback", "state_unverified"]
ClientState = Literal["active", "revoked", "expired"]

CLIENT_ID: Final = re.compile(r"^cli_[0-9a-f]{24}$")
CLIENT_LABEL: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
#: An exact browser origin as the settings accept it (scheme://host[:port], no path); validated again here so a
#: corrupted row can never bind a credential to something else.
ORIGIN: Final = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?$|^https?://\[[0-9A-Fa-f:.]+\](:\d{1,5})?$")
DIGEST: Final = re.compile(r"^[0-9a-f]{64}$")
REVISION_KEY: Final = "credential_revision"
ANCHOR_NAME: Final = "auth-anchor.json"
_TS_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"
_TS_CHARS: Final = len("2026-01-01T00:00:00.000000Z")
MAX_ORIGIN_CHARS: Final = 255
DIGEST_CHARS: Final = 64


class CredentialStateInvalidError(RuntimeError):
    """The stored credential state violates its invariants; it is not used, and nothing is repaired."""

    code = "credential_state_invalid"


class AnchorInvalidError(RuntimeError):
    code = "credential_anchor_invalid"


def ts(dt: datetime) -> str:
    """Fixed-width UTC text (the store's format; lexical order is chronological)."""
    return dt.astimezone(UTC).strftime(_TS_FORMAT)


def parse_ts(value: object) -> datetime:
    if not isinstance(value, str) or len(value) != _TS_CHARS:
        raise CredentialStateInvalidError("a stored time is malformed")
    try:
        return datetime.strptime(value, _TS_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise CredentialStateInvalidError("a stored time is malformed") from None


def scopes_text(scopes: frozenset[Scope]) -> str:
    return ",".join(sorted(s.value for s in scopes))


def parse_scopes(value: object) -> frozenset[Scope]:
    if not isinstance(value, str) or not value:
        raise CredentialStateInvalidError("stored scopes are malformed")
    parts = value.split(",")
    try:
        scopes = frozenset(Scope(p) for p in parts)
    except ValueError:
        raise CredentialStateInvalidError("stored scopes name an unknown scope") from None
    if len(scopes) != len(parts) or scopes_text(scopes) != value:
        raise CredentialStateInvalidError("stored scopes are not canonical")
    return scopes


@dataclass(frozen=True)
class ClientRecord:
    client_id: str
    label: str
    scopes: frozenset[Scope]
    origin: str
    created_at: datetime
    refreshed_at: datetime
    absolute_expires_at: datetime
    generation: int
    revoked_at: datetime | None = None
    revoke_reason: str | None = None

    def idle_expires_at(self, policy: AuthPolicy) -> datetime:
        return min(self.refreshed_at + timedelta(seconds=policy.refresh_idle_ttl_s), self.absolute_expires_at)

    def state(self, now: datetime, policy: AuthPolicy) -> ClientState:
        if self.revoked_at is not None:
            return "expired" if self.revoke_reason == "expired" else "revoked"
        return "expired" if now >= self.idle_expires_at(policy) else "active"


def _record(row: Any) -> ClientRecord:
    if not isinstance(row.client_id, str) or not CLIENT_ID.fullmatch(row.client_id):
        raise CredentialStateInvalidError("a stored client identifier is malformed")
    if not isinstance(row.label, str) or not CLIENT_LABEL.fullmatch(row.label):
        raise CredentialStateInvalidError("a stored client label is malformed")
    if not isinstance(row.origin, str) or len(row.origin) > MAX_ORIGIN_CHARS or not ORIGIN.fullmatch(row.origin):
        raise CredentialStateInvalidError("a stored client origin is malformed")
    if not isinstance(row.refresh_generation, int) or row.refresh_generation < 1:
        raise CredentialStateInvalidError("a stored refresh generation is malformed")
    revoked_at = None if row.revoked_at is None else parse_ts(row.revoked_at)
    if (revoked_at is None) != (row.revoke_reason is None) or (
        row.revoke_reason is not None and row.revoke_reason not in REVOKE_REASONS
    ):
        raise CredentialStateInvalidError("a stored revocation is incomplete")
    rec = ClientRecord(
        client_id=row.client_id,
        label=row.label,
        scopes=parse_scopes(row.scopes),
        origin=row.origin,
        created_at=parse_ts(row.created_at),
        refreshed_at=parse_ts(row.refreshed_at),
        absolute_expires_at=parse_ts(row.absolute_expires_at),
        generation=row.refresh_generation,
        revoked_at=revoked_at,
        revoke_reason=row.revoke_reason,
    )
    if not rec.created_at <= rec.refreshed_at <= rec.absolute_expires_at:
        raise CredentialStateInvalidError("stored client times are out of order")
    return rec


# ------------------------------------------------------------------------------------------- revision
def revision(conn: Connection) -> int:
    value = conn.execute(select(storage_metadata.c.value).where(storage_metadata.c.name == REVISION_KEY)).scalar()
    if value is None:
        return 0
    if not str(value).isdigit():
        raise CredentialStateInvalidError("the stored credential revision is malformed")
    return int(value)


def set_revision(conn: Connection, value: int) -> None:
    done = conn.execute(
        update(storage_metadata).where(storage_metadata.c.name == REVISION_KEY).values(value=str(value))
    ).rowcount
    if not done:
        conn.execute(insert(storage_metadata).values(name=REVISION_KEY, value=str(value)))


def _bump(conn: Connection) -> int:
    value = revision(conn) + 1
    set_revision(conn, value)
    return value


# ---------------------------------------------------------------------------------------------- reads
def _client_row(conn: Connection, client_id: str) -> Any:
    return conn.execute(select(auth_clients).where(auth_clients.c.client_id == client_id)).one_or_none()


def load_state(conn: Connection) -> tuple[int, list[ClientRecord]]:
    """The revision and every stored client, validated (``CredentialStateInvalidError`` on any violation)."""
    rows = conn.execute(select(auth_clients).order_by(auth_clients.c.id)).all()
    records = [_record(r) for r in rows]
    current: dict[int, int] = {
        int(pk): int(n)
        for pk, n in conn.execute(
            select(auth_refresh_tokens.c.client_pk, func.count())
            .where(auth_refresh_tokens.c.state == "current")
            .group_by(auth_refresh_tokens.c.client_pk)
        ).all()
    }
    for row, rec in zip(rows, records, strict=True):
        expected = 0 if rec.revoked_at is not None else 1
        if current.get(row.id, 0) != expected:
            raise CredentialStateInvalidError("a client does not hold exactly one current refresh credential")
    bad_digest = conn.execute(
        select(func.count())
        .select_from(auth_refresh_tokens)
        .where(func.length(auth_refresh_tokens.c.token_hash) != DIGEST_CHARS)
    ).scalar_one()
    if bad_digest:
        raise CredentialStateInvalidError("a stored refresh digest is malformed")
    return revision(conn), records


def list_clients(conn: Connection) -> list[ClientRecord]:
    return [_record(r) for r in conn.execute(select(auth_clients).order_by(auth_clients.c.id)).all()]


# --------------------------------------------------------------------------------------------- writes
def create_client(conn: Connection, rec: ClientRecord, refresh_digest: str) -> int:
    """Store a new client with its first refresh digest. Returns the new revision."""
    pk = conn.execute(
        insert(auth_clients).values(
            client_id=rec.client_id,
            label=rec.label,
            scopes=scopes_text(rec.scopes),
            origin=rec.origin,
            created_at=ts(rec.created_at),
            refreshed_at=ts(rec.refreshed_at),
            absolute_expires_at=ts(rec.absolute_expires_at),
            refresh_generation=rec.generation,
        )
    ).inserted_primary_key
    if pk is None:  # pragma: no cover - SQLite returns the key of every single-row insert
        raise RuntimeError("insert returned no primary key")
    conn.execute(
        insert(auth_refresh_tokens).values(
            token_hash=refresh_digest,
            client_pk=int(pk[0]),
            generation=rec.generation,
            state="current",
            issued_at=ts(rec.refreshed_at),
        )
    )
    return _bump(conn)


def _revoke_row(conn: Connection, row: Any, reason: RevokeReason, now: datetime) -> None:
    """End the family: the client is revoked, and of its digests only the last one issued is kept (until the purge).
    The earlier ones served reuse detection while the family lived; once it has ended every credential of it is
    refused anyway, so keeping them would only grow the store (bounded state, module docstring)."""
    conn.execute(
        update(auth_clients)
        .where(auth_clients.c.id == row.id, auth_clients.c.revoked_at.is_(None))
        .values(revoked_at=ts(now), revoke_reason=reason)
    )
    conn.execute(
        update(auth_refresh_tokens)
        .where(auth_refresh_tokens.c.client_pk == row.id, auth_refresh_tokens.c.state == "current")
        .values(state="retired")
    )
    conn.execute(
        delete(auth_refresh_tokens).where(
            auth_refresh_tokens.c.client_pk == row.id,
            auth_refresh_tokens.c.generation < int(row.refresh_generation),
        )
    )


RotationOutcome = Literal[
    "rotated", "reused", "unknown", "revoked", "expired", "rotation_limit", "time_uncertain", "origin_mismatch"
]


@dataclass(frozen=True)
class Rotation:
    outcome: RotationOutcome
    client: ClientRecord | None = None


def rotate_refresh(  # noqa: PLR0911 - one return per documented outcome
    conn: Connection, presented: str, new_digest: str, *, now: datetime, policy: AuthPolicy, origin: str
) -> Rotation:
    """Exchange the refresh credential with digest ``presented`` for ``new_digest`` (one transaction).

    * current digest of an active client: retired, ``new_digest`` becomes current (``rotated``);
    * a retired digest of an active client: a rotated-out credential presented again; the whole family is revoked
      (``reused``, ADR-B11 condition 7);
    * the request comes from another origin than the client enrolled from (``origin_mismatch``): refused, nothing
      changes (a rotated-out credential is still detected as a reuse first, whatever the origin);
    * the client is revoked (``revoked``) or past its idle or absolute lifetime (``expired``, then revoked as such);
    * the family holds ``max_refresh_generations`` credentials already (``rotation_limit``; ended with the stored
      reason ``expired``: it reached the end of its life);
    * the wall clock reads well before the last issuance (``time_uncertain``): refused, nothing changes;
    * no such digest (``unknown``)."""
    tok = conn.execute(select(auth_refresh_tokens).where(auth_refresh_tokens.c.token_hash == presented)).one_or_none()
    if tok is None:
        return Rotation("unknown")
    row = conn.execute(select(auth_clients).where(auth_clients.c.id == tok.client_pk)).one()
    rec = _record(row)
    if rec.revoked_at is not None:
        return Rotation("revoked", rec)
    if tok.state != "current":
        _revoke_row(conn, row, "refresh_reuse", now)
        _bump(conn)
        return Rotation("reused", replace(rec, revoked_at=now, revoke_reason="refresh_reuse"))
    if rec.origin != origin:
        return Rotation("origin_mismatch", rec)
    if now < rec.refreshed_at - timedelta(seconds=policy.clock_rollback_tolerance_s):
        return Rotation("time_uncertain", rec)
    if rec.state(now, policy) == "expired":
        _revoke_row(conn, row, "expired", now)
        _bump(conn)
        return Rotation("expired", replace(rec, revoked_at=now, revoke_reason="expired"))
    if rec.generation >= policy.max_refresh_generations:
        _revoke_row(conn, row, "expired", now)
        _bump(conn)
        return Rotation("rotation_limit", replace(rec, revoked_at=now, revoke_reason="expired"))
    generation = rec.generation + 1
    conn.execute(
        update(auth_refresh_tokens).where(auth_refresh_tokens.c.token_hash == presented).values(state="retired")
    )
    conn.execute(
        insert(auth_refresh_tokens).values(
            token_hash=new_digest, client_pk=row.id, generation=generation, state="current", issued_at=ts(now)
        )
    )
    conn.execute(
        update(auth_clients)
        .where(auth_clients.c.id == row.id)
        .values(refreshed_at=ts(now), refresh_generation=generation)
    )
    _bump(conn)
    return Rotation("rotated", replace(rec, refreshed_at=now, generation=generation))


def revoke_client(conn: Connection, client_id: str, reason: RevokeReason, now: datetime) -> ClientRecord | None:
    """Revoke one client (idempotent). None when no such client exists."""
    row = _client_row(conn, client_id)
    return None if row is None else _revoke_record(conn, row, reason, now)


def _revoke_record(conn: Connection, row: Any, reason: RevokeReason, now: datetime) -> ClientRecord:
    rec = _record(row)
    if rec.revoked_at is not None:
        return rec
    _revoke_row(conn, row, reason, now)
    _bump(conn)
    return replace(rec, revoked_at=now, revoke_reason=reason)


LogoutOutcome = Literal["logout", "refresh_reuse", "origin_mismatch", "ended", "unknown"]


@dataclass(frozen=True)
class Logout:
    outcome: LogoutOutcome
    client: ClientRecord | None = None


def revoke_by_refresh(conn: Connection, presented: str, now: datetime, origin: str) -> Logout:
    """Logout with a refresh credential, by the same rules as ``rotate_refresh``:

    * the current credential of an active client, from the origin it enrolled from: the client is revoked
      (``logout``);
    * from another origin (``origin_mismatch``): refused, nothing changes (two frontends on one host share the
      cookie; one must not end the other's session);
    * a rotated-out credential of an active client: a reuse, the family is revoked whatever the origin
      (``refresh_reuse``);
    * a client that has already ended (``ended``) or no such digest (``unknown``): nothing changes."""
    tok = conn.execute(select(auth_refresh_tokens).where(auth_refresh_tokens.c.token_hash == presented)).one_or_none()
    if tok is None:
        return Logout("unknown")
    row = conn.execute(select(auth_clients).where(auth_clients.c.id == tok.client_pk)).one()
    rec = _record(row)
    if rec.revoked_at is not None:
        return Logout("ended", rec)
    if tok.state != "current":
        return Logout("refresh_reuse", _revoke_record(conn, row, "refresh_reuse", now))
    if rec.origin != origin:
        return Logout("origin_mismatch", rec)
    return Logout("logout", _revoke_record(conn, row, "logout", now))


def revoke_all(conn: Connection, reason: RevokeReason, now: datetime) -> list[str]:
    """Revoke every active client. Returns their identifiers."""
    rows = conn.execute(select(auth_clients).where(auth_clients.c.revoked_at.is_(None))).all()
    for row in rows:
        _revoke_row(conn, row, reason, now)
    if rows:
        _bump(conn)
    return [r.client_id for r in rows]


def delete_all(conn: Connection) -> int:
    """Remove every client and refresh digest (``auth-reset``). Works on a state that fails validation."""
    conn.execute(delete(auth_refresh_tokens))
    n = conn.execute(delete(auth_clients)).rowcount
    _bump(conn)
    return int(n)


def purge(conn: Connection, now: datetime, policy: AuthPolicy) -> dict[str, int]:
    """Bound the stored state: mark clients past their lifetime as expired (which keeps only their last digest) and
    delete clients that ended more than ``ended_client_retention_s`` ago, with their remaining digest. The digests of
    a family that has not ended are never deleted (reuse detection over the whole life of the family); their number
    is bounded by ``max_refresh_generations``."""
    expired = 0
    for row in conn.execute(select(auth_clients).where(auth_clients.c.revoked_at.is_(None))).all():
        if _record(row).state(now, policy) == "expired":
            _revoke_row(conn, row, "expired", now)
            expired += 1
    if expired:
        _bump(conn)
    cutoff = ts(now - timedelta(seconds=policy.ended_client_retention_s))
    ended = [
        r.id
        for r in conn.execute(
            select(auth_clients.c.id).where(auth_clients.c.revoked_at.is_not(None), auth_clients.c.revoked_at < cutoff)
        ).all()
    ]
    if ended:
        conn.execute(delete(auth_refresh_tokens).where(auth_refresh_tokens.c.client_pk.in_(ended)))
        conn.execute(delete(auth_clients).where(auth_clients.c.id.in_(ended)))
    return {"expired": expired, "deleted": len(ended)}


# --------------------------------------------------------------------------------------------- anchor
class CredentialAnchor:
    """``auth-anchor.json``: the highest credential revision committed (not secret; rollback detection only)."""

    FORMAT: Final = "auralis-credential-anchor"

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> int | None:
        check_file(self.path)
        if not self.path.exists():
            return None
        try:
            doc = json.loads(self.path.read_bytes()[:4096].decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            raise AnchorInvalidError("the credential anchor cannot be read") from None
        if (
            not isinstance(doc, dict)
            or set(doc) != {"format", "version", "revision"}
            or doc["format"] != self.FORMAT
            or doc["version"] != 1
            or not isinstance(doc["revision"], int)
            or isinstance(doc["revision"], bool)
            or doc["revision"] < 0
        ):
            raise AnchorInvalidError("the credential anchor is not valid")
        return int(doc["revision"])

    def write(self, value: int) -> None:
        doc = {"format": self.FORMAT, "version": 1, "revision": value}
        atomic_write_bytes(self.path, (json.dumps(doc, sort_keys=True) + "\n").encode("utf-8"))


@dataclass(frozen=True)
class Reconciliation:
    """What start-up did about the anchor."""

    outcome: Literal["consistent", "rollback", "unverified"]
    revoked: tuple[str, ...]
    revision: int


def reconcile_with_anchor(
    conn: Connection, anchor_revision: int | None, *, anchor_valid: bool, now: datetime
) -> Reconciliation:
    """Compare the stored revision with the anchor's (inside the start-up transaction); revoke every active client
    of an older or unverifiable state. The caller writes the returned revision to the anchor after the commit."""
    current = revision(conn)
    active = conn.execute(
        select(func.count()).select_from(auth_clients).where(auth_clients.c.revoked_at.is_(None))
    ).scalar_one()
    if not anchor_valid or (anchor_revision is None and active):
        revoked = revoke_all(conn, "state_unverified", now)
        return Reconciliation("unverified", tuple(revoked), revision(conn))
    if anchor_revision is not None and anchor_revision > current:
        revoked = revoke_all(conn, "state_rollback", now)
        set_revision(conn, anchor_revision + 1)
        return Reconciliation("rollback", tuple(revoked), anchor_revision + 1)
    return Reconciliation("consistent", (), current)


# -------------------------------------------------------------------------------------------- backends
Job = Callable[[Connection], T]


def volatile_engine() -> Engine:
    """An in-memory database holding only the credential tables (storage disabled). Nothing reaches the disk."""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine, "connect")
    def _foreign_keys(dbapi_conn: Any, _record: Any) -> None:
        dbapi_conn.execute("PRAGMA foreign_keys = ON")

    storage_metadata.create(engine)
    auth_clients.create(engine)
    auth_refresh_tokens.create(engine)
    return engine


class CredentialBackend:
    """Runs credential jobs, each in one transaction, and keeps the anchor current (module docstring: revision and
    rollback).

    Pending revocations: the ids of revocations the store has not recorded are tracked here (``hold_ahead``,
    ``recorded``). Every transaction states which of them it carries (``covered``). While one that it does not carry
    is outstanding, the transaction writes the anchor one revision ahead of the revision it is about to commit,
    *before* the commit, so that neither the commit nor a crash right after it leaves that revocation without an
    anchor ahead of the database. ``held`` says whether every outstanding one has that protection. The anchor, the
    revisions and the pending ids are changed under one lock: the event loop (``hold_ahead``) and the store's writer
    thread (``run_sync``) both use them."""

    def __init__(
        self,
        mode: Literal["persistent", "volatile"],
        transaction: Callable[[], Any],
        runner: Callable[[Callable[[], Any]], Awaitable[Any]] | None,
        anchor: CredentialAnchor | None,
        on_anchor_failure: Callable[[], None] | None = None,
    ) -> None:
        self.mode = mode
        self._transaction = transaction
        self._runner = runner
        self.anchor = anchor
        self._on_anchor_failure = on_anchor_failure
        self._lock = threading.RLock()
        #: The revision of the last committed transaction.
        self.last_revision = 0
        #: The revision the anchor was put ahead to; the next transaction raises the database to it.
        self.floor = 0
        #: The revision a transaction is about to commit (between its last statement and its commit), else None.
        self._committing: int | None = None
        #: Revocations the store has not recorded (client ids).
        self._pending: set[str] = set()
        #: Every pending revocation is protected by an anchor ahead of the database (always true without any).
        self.held = True
        #: The last anchor write failed: the anchor is behind the database (retried with every transaction).
        self.anchor_behind = False

    def run_sync(self, job: Job[T], covered: frozenset[str] = frozenset()) -> T:
        """The job in one transaction (on the calling thread); the anchor is written after a revision change, and
        retried while it is behind. A job runs only after the revocations the store missed that it carries
        (``covered``, prepended by the caller), so raising the revision to ``floor`` in the same transaction is safe;
        for the others the anchor is put ahead of this commit before it happens."""
        committed = False
        try:
            with self._transaction() as conn:
                before = revision(conn)
                result = job(conn)
                after = revision(conn)
                if after < self.floor:
                    set_revision(conn, self.floor)
                    after = self.floor
                with self._lock:
                    self._committing = after
                    if self._pending - covered:
                        self._hold_above(after)
            committed = True
        finally:
            with self._lock:
                self._committing = None
                if committed:
                    self.last_revision = after
                    if self.floor <= after and (after != before or self.anchor_behind):
                        self.write_anchor(after)
        return result

    def write_anchor(self, value: int) -> bool:
        if self.anchor is None:
            return True
        with self._lock:
            try:
                self.anchor.write(value)
            except (OSError, UnsafeStoragePathError):
                # The change is committed; an anchor behind the database only weakens rollback detection of an
                # unexpected replacement until a later write succeeds; it never makes a credential valid.
                self.anchor_behind = True
                if self._on_anchor_failure is not None:
                    self._on_anchor_failure()
                return False
            self.anchor_behind = False
            return True

    def retry_anchor(self) -> bool:
        """Write the anchor again if it is behind (stop, diagnostics). True when it is current."""
        with self._lock:
            return not self.anchor_behind or self.write_anchor(max(self.last_revision, self.floor))

    def hold_ahead(self, client_id: str) -> bool:
        """A revocation the store did not record: keep the anchor ahead of the database (and of a transaction about
        to commit), so that a start before the store records it revokes every client. True when a restart can no
        longer reactivate the revoked client (always for the volatile backend, whose state ends with the process)."""
        with self._lock:
            self._pending.add(client_id)
            current = self.last_revision if self._committing is None else max(self.last_revision, self._committing)
            self._hold_above(current)
            return self.held

    def recorded(self, client_ids: Iterable[str]) -> None:
        """The store has recorded these revocations (their transaction committed)."""
        with self._lock:
            self._pending.difference_update(client_ids)
            if not self._pending:
                self.held = True

    def _hold_above(self, current: int) -> None:
        """Make the anchor exceed ``current`` (caller holds the lock); ``held`` reports whether it does."""
        if self.mode == "volatile":
            self.held = True
            return
        if self.anchor is None:
            self.held = False
            return
        if self.floor > current:
            self.held = True  # already ahead (the floor is set only by a successful write)
            return
        target = current + 1
        try:
            self.anchor.write(target)
        except (OSError, UnsafeStoragePathError):
            self.held = False
            return
        self.floor = target
        self.anchor_behind = False
        self.held = True

    async def run(self, job: Job[T], covered: frozenset[str] = frozenset()) -> T:
        """The job on the backend's writer (the store's single writer thread when persistent)."""
        if self._runner is None:
            return self.run_sync(job, covered)
        result: T = await self._runner(lambda: self.run_sync(job, covered))
        return result
