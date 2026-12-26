"""The consent of the local user: its rows, its changes, and the register everything else asks.

**Subject.** Consent belongs to the one local identity of this gateway (ADR-B11), under ``LOCAL_SUBJECT``: not to an
application client, a token or a device. Enrolling, renewing or revoking a client neither gives consent nor ends it.

**States.** No row: never asked. ``granted``, for one version of one notice (``domain/notices.py``). ``withdrawn``: the
user refused, before or after a grant. ``not_asked`` with a time: a grant that ended without the user, because the
notice changed or a backup was restored; it must be asked again. Only ``granted`` for the version in force permits.

**Revision.** Every change raises the revision of its purpose, for good. Work remembers the revision it began under, and
goes on only while that same one is in force: a grant that follows a withdrawal does not revive earlier work. The
revision is taken when an operation is admitted, before it waits for anything (``ConsentRegister.admit``): a grant that
is given while it waits does not authorise it either.

**Register.** ``ConsentRegister`` holds what the last committed transaction says. It is filled when the store opens and
published by the writer thread directly after a commit, so whoever asks it never waits for the database. It answers
"permitted" for a state it knows to be committed, and raises for one it does not know.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy import Connection, delete, func, insert, select, update

from ..domain.application import ConsentPurpose
from ..domain.notices import current_version
from .schema import consent_records, privacy_events

ConsentStatus = Literal["granted", "withdrawn", "not_asked"]
#: What the user can decide.
Decision = Literal["granted", "withdrawn"]

#: The one local user (ADR-B11): not a name, only the key that says whose consent it is.
LOCAL_SUBJECT: Final = "local_user"
#: Changes kept in the audit for each topic (each purpose, and the retention setting); the oldest are dropped.
AUDIT_LIMIT: Final = 250
RETENTION_TOPIC: Final = "retention"


@dataclass(frozen=True)
class ConsentState:
    purpose: ConsentPurpose
    status: ConsentStatus
    #: The version of the notice the user agreed to; null unless granted.
    policy_version: str | None = None
    changed_at: str | None = None
    #: 0: never changed.
    revision: int = 0

    @property
    def in_force(self) -> bool:
        return self.status == "granted" and self.policy_version == current_version(self.purpose)


class ConsentUnavailableError(RuntimeError):
    """Whether the user consents cannot be established now. It is never read as consent."""


@dataclass(frozen=True)
class Admission:
    """What an operation was admitted under: the revision of the grant in force then, or None."""

    grant: int | None
    #: False: it could not be established then.
    known: bool = True

    def required(self) -> int | None:
        if not self.known:
            raise ConsentUnavailableError("the consent could not be established when the operation began")
        return self.grant


class ConsentRegister:
    """What is committed, for any thread. Changed by the writer thread; ``withdrawing`` and ``unsettle`` by whoever
    changes consent (one change at a time, ``privacy/service.py``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[ConsentPurpose, ConsentState] = {}
        #: Purposes whose committed state must not be relied on: True while the user's withdrawal is being written
        #: (refused), False after a change whose outcome could not be established (unavailable).
        self._held: dict[ConsentPurpose, bool] = {}

    def load(self, states: Iterable[ConsentState]) -> None:
        with self._lock:
            self._states, self._held = {s.purpose: s for s in states}, {}

    def clear(self) -> None:
        self.load(())

    def publish(self, state: ConsentState) -> None:
        with self._lock:
            self._states[state.purpose] = state
            self._held.pop(state.purpose, None)

    def settled(self, purpose: ConsentPurpose) -> bool:
        """Whether what is committed for ``purpose`` is known, and no withdrawal of it is outstanding."""
        with self._lock:
            return purpose not in self._held

    def last_revision(self, purpose: ConsentPurpose) -> int:
        """The revision that was published last, whatever has been going on since; 0 if there was none."""
        with self._lock:
            state = self._states.get(purpose)
            return 0 if state is None else state.revision

    def withdrawing(self, purpose: ConsentPurpose) -> None:
        """From now on nothing is permitted for ``purpose``, whatever is still committed."""
        with self._lock:
            self._held[purpose] = True

    def unsettle(self, purpose: ConsentPurpose) -> None:
        with self._lock:
            self._held[purpose] = False

    def unsettled(self) -> list[ConsentPurpose]:
        with self._lock:
            return [p for p, withdrawing in self._held.items() if not withdrawing]

    def state(self, purpose: ConsentPurpose) -> ConsentState:
        """The committed state; an error while it is unknown or being withdrawn."""
        with self._lock:
            state = self._states.get(purpose)
            if state is None or purpose in self._held:
                raise ConsentUnavailableError("the consent cannot be established now")
            return state

    def grant(self, purpose: ConsentPurpose) -> int | None:
        """The revision of the grant in force, or None when the user has not consented."""
        with self._lock:
            if self._held.get(purpose):
                return None
        state = self.state(purpose)
        return state.revision if state.in_force else None

    def admit(self, purpose: ConsentPurpose) -> Admission:
        """For an operation that begins now. Never raises: the operation decides what it refuses, and in which order."""
        try:
            return Admission(self.grant(purpose))
        except ConsentUnavailableError:
            return Admission(None, known=False)

    def permits(self, purpose: ConsentPurpose, revision: int | None) -> bool:
        """Whether work begun under ``revision`` may go on. An unknown state permits nothing."""
        try:
            return revision is not None and self.grant(purpose) == revision
        except ConsentUnavailableError:
            return False


# ------------------------------------------------------------------------------------------- rows (one transaction)
def read_consents(conn: Connection) -> dict[ConsentPurpose, ConsentState]:
    """The state of every purpose, in the order of their definition."""
    c = consent_records.c
    rows = {r.purpose: r for r in conn.execute(select(consent_records).where(c.subject == LOCAL_SUBJECT))}
    return {
        purpose: ConsentState(purpose, "not_asked")
        if (r := rows.get(purpose.value)) is None
        else ConsentState(purpose, r.status, r.policy_version, r.changed_at, r.revision)
        for purpose in ConsentPurpose
    }


def decide(
    conn: Connection, purpose: ConsentPurpose, decision: Decision, now: str, least: int = 0
) -> tuple[ConsentState, bool]:
    """Record what the user decided; returns the state and whether it changed. A decision already in force changes
    nothing: no row, no time, no audit. ``least``: the least revision a change may get."""
    before = read_consents(conn)[purpose]
    if before.in_force if decision == "granted" else before.status == decision:
        return before, False
    version = current_version(purpose) if decision == "granted" else None
    after = ConsentState(purpose, decision, version, now, max(before.revision + 1, least))
    _store(conn, after)
    audit(conn, now, purpose.value, decision, version)
    return after, True


def end_grants(conn: Connection, now: str, *, restored: bool) -> int:
    """End the grants that no longer hold: all of them in a restored database (it may be older than a withdrawal), and
    those given for another version of their notice. A withdrawal stays one. Returns how many ended."""
    ended = 0
    for state in read_consents(conn).values():
        if state.status != "granted" or (state.in_force and not restored):
            continue
        _store(conn, ConsentState(state.purpose, "not_asked", None, now, state.revision + 1))
        change = "ended_by_restore" if restored else "ended_by_new_notice"
        audit(conn, now, state.purpose.value, change, state.policy_version)
        ended += 1
    return ended


def _store(conn: Connection, state: ConsentState) -> None:
    c = consent_records.c
    values = {
        "status": state.status,
        "policy_version": state.policy_version,
        "changed_at": state.changed_at,
        "revision": state.revision,
    }
    key = (c.subject == LOCAL_SUBJECT, c.purpose == state.purpose.value)
    if not conn.execute(update(consent_records).where(*key).values(**values)).rowcount:
        conn.execute(insert(consent_records).values(subject=LOCAL_SUBJECT, purpose=state.purpose.value, **values))


def audit(conn: Connection, now: str, topic: str, change: str, detail: str | None) -> None:
    """One actual change, in the transaction that makes it. The newest ``AUDIT_LIMIT`` of each topic are kept."""
    e = privacy_events.c
    conn.execute(
        insert(privacy_events).values(at=now, subject=LOCAL_SUBJECT, topic=topic, change=change, detail=detail)
    )
    kept = select(e.id).where(e.topic == topic).order_by(e.id.desc()).limit(AUDIT_LIMIT).subquery()
    oldest = select(func.min(kept.c.id)).scalar_subquery()
    conn.execute(delete(privacy_events).where(e.topic == topic, e.id < oldest))
