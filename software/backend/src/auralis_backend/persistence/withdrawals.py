"""Withdrawals the database does not hold yet, kept beside it so that a restart cannot undo them.

A withdrawal is refused work at once, in memory (``ConsentRegister.withdrawing``), and stored by the writer. Until that
transaction has committed the stored row still says "granted", and a process that ends in between would leave exactly
that to the next start. ``consent-withdrawals.json`` closes the gap:

* it is written **before** the transaction, atomically and flushed to the disk, and names each purpose with the highest
  revision that the withdrawal ends;
* when the store opens, every grant up to that revision is ended in the start-up transaction, before any consent is
  loaded (``apply``);
* a purpose leaves the file after the commit of its withdrawal. If that fails the entry is harmless: a later grant
  always gets a revision above every entry (``above``), so an old entry cannot end it.

Three outcomes follow, and they are told apart (``privacy/service.py``, readiness and shutdown):

* **stored**: the transaction committed;
* **protected**: it did not, but the file names the withdrawal; a restart keeps it;
* **unprotected**: neither could be written (a full or failing disk). The withdrawal is in force for as long as the
  process runs, nothing durable knows of it, and nothing says otherwise.

**What the start believes.** Only this module writes the file, always the same bytes for the same entries, with a
SHA-256 over all of its other content. So the file is taken for what it says only if it is, byte for byte, what would be
written for the entries read from it: a changed revision, a key that occurs twice, another type, an additional field, a
missing end or another layout are all noticed. Then something was withdrawn and it is not certain what: every grant ends
and has to be asked again. The same holds for a file of a later release, and for one that names nothing, which is never
written. The first version of the format had no checksum: what it names is withdrawn, and every other grant ends too.

A process that ends while it replaces the file leaves a temporary one, which is read like the file itself: the
withdrawal had begun. A file that cannot be read at the moment keeps the store closed; nothing is concluded from it.

The file can end a consent and never give one. The checksum finds accidents. Like the credential anchor
(``auth/repository.py``) the file is neither secret nor protected against someone with the user's privileges, who can
write another one, delete it or put the whole storage directory back to an earlier state.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection

from ..domain.application import ConsentPurpose
from ..security.paths import UnsafeStoragePathError, atomic_write_bytes, check_file, interrupted_writes
from .consent import decide, read_consents

FILE_NAME: Final = "consent-withdrawals.json"
FORMAT: Final = "auralis-consent-withdrawals"
VERSION: Final = 2
MAX_BYTES: Final = 4096
#: A revision counts the decisions of one person. Far below what the column holds, so that the next ones fit as well.
MAX_REVISION: Final = 2**31 - 1


class OutstandingWithdrawals:
    """Used by the writer thread and by the worker that writes the protection ahead of it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        #: Held while the file is written, by the two threads that do; taken before ``_lock``.
        self._file = threading.Lock()
        #: Held for moments only: the event loop asks too, and must not wait for a disk.
        self._lock = threading.Lock()
        #: What the user withdrew and the database does not hold, with the highest revision it ends.
        self._outstanding: dict[ConsentPurpose, int] = {}
        #: What the file says (it may still name what has been stored since).
        self._written: dict[ConsentPurpose, int] = {}

    def outstanding(self) -> dict[ConsentPurpose, int]:
        with self._lock:
            return dict(self._outstanding)

    def protected(self, purpose: ConsentPurpose) -> bool:
        """Whether a restart would keep the outstanding withdrawal of ``purpose``."""
        with self._lock:
            return purpose in self._outstanding and self._written.get(purpose, 0) >= self._outstanding[purpose]

    def above(self, purpose: ConsentPurpose) -> int:
        """The least revision of a new grant: no entry of the file reaches it."""
        with self._lock:
            return self._written.get(purpose, 0) + 1

    def load(self) -> tuple[dict[ConsentPurpose, int], bool]:
        """For the start: what the file and an interrupted replacement of it name, and whether that is certain to be
        all that was withdrawn. ``OSError`` or ``UnsafeStoragePathError`` if it cannot be read."""
        with self._file:
            self._outstanding, self._written = {}, {}
            certain = True
            for path in (self.path, *interrupted_writes(self.path)):
                if (raw := self._read(path)) is None:
                    continue
                entries, sound = _parse(raw)
                certain = certain and sound
                for purpose, revision in entries.items():
                    self._written[purpose] = max(revision, self._written.get(purpose, 0))
            return dict(self._written), certain

    def add(self, purpose: ConsentPurpose, revision: int, wanted: Callable[[], bool]) -> bool:
        """The user withdraws every grant of ``purpose`` up to ``revision``. Whether that is durable now. ``wanted`` is
        asked when no other thread writes the file: False once the withdrawal has been stored, which may be first."""
        with self._file:
            if not wanted():
                return False
            with self._lock:
                self._outstanding[purpose] = max(revision, self._outstanding.get(purpose, 0))
            if not self.protected(purpose):
                with contextlib.suppress(OSError, UnsafeStoragePathError):
                    self._write(self.outstanding())
            return self.protected(purpose)

    def settle(self, purpose: ConsentPurpose) -> None:
        """The database holds a decision for ``purpose``."""
        with self._file:
            with self._lock:
                self._outstanding.pop(purpose, None)
            if purpose in self._written:
                self._rewrite()

    def settle_all(self) -> None:
        """The start-up transaction has applied the file, whatever it said."""
        with self._file:
            with self._lock:
                self._outstanding = {}
            self._rewrite()

    def _rewrite(self) -> None:
        """Leave in the file what is outstanding; an entry that stays although it is not has no effect."""
        with contextlib.suppress(OSError, UnsafeStoragePathError):
            if left := self.outstanding():
                self._write(left)
            else:
                for path in (*interrupted_writes(self.path), self.path):
                    path.unlink(missing_ok=True)
                with self._lock:
                    self._written = {}

    def _write(self, entries: dict[ConsentPurpose, int]) -> None:
        atomic_write_bytes(self.path, _encode(entries))
        with self._lock:
            self._written = entries

    @staticmethod
    def _read(path: Path) -> bytes | None:
        check_file(path)
        try:
            with path.open("rb") as f:
                return f.read(MAX_BYTES + 1)
        except FileNotFoundError:  # the only answer that means "there is none"
            return None


def _encode(entries: dict[ConsentPurpose, int], version: int = VERSION) -> bytes:
    """The one form in which ``entries`` are written; the first version is only compared with."""
    doc: dict[str, Any] = {
        "format": FORMAT,
        "version": version,
        "withdrawals": {p.value: n for p, n in entries.items()},
    }
    if version == VERSION:
        doc["sha256"] = hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()
    return (json.dumps(doc, sort_keys=True) + "\n").encode("utf-8")


def _parse(raw: bytes) -> tuple[dict[ConsentPurpose, int], bool]:
    """What a file names, and whether that is certain. Nothing is taken from one that this application did not write
    in exactly this form."""
    try:
        doc: Any = json.loads(raw) if len(raw) <= MAX_BYTES else None
        entries = {ConsentPurpose(name): revision for name, revision in doc["withdrawals"].items()}
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return {}, False
    if not entries or not all(type(revision) is int and 0 < revision <= MAX_REVISION for revision in entries.values()):
        return {}, False
    if raw == _encode(entries):
        return entries, True
    return (entries if raw == _encode(entries, version=1) else {}), False


def apply(conn: Connection, entries: dict[ConsentPurpose, int], now: str) -> list[ConsentPurpose]:
    """Record the withdrawals the database does not hold; returns them. A decision with a higher revision came later
    and stays."""
    if not entries:
        return []
    stored = read_consents(conn)
    missing = [
        p for p, revision in entries.items() if stored[p].revision <= revision and stored[p].status != "withdrawn"
    ]
    for purpose in missing:
        decide(conn, purpose, "withdrawn", now)
    return missing
