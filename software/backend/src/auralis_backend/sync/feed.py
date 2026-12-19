"""Change feed reader: incremental, resumable retrieval of committed changes (internal; no endpoint in this release).

offline-synchronization-architecture.md, layer 5. A consumer reads the change log in commit order, page by page,
with an opaque cursor, and advances its own stored position only after it has durably applied a page.

Cursor (opaque to clients; base64url, at most 128 characters)::

    version u8 | epoch u32 | position u64 | high_watermark u64 | floor_at_issue u64 | expires_at u64 (unix s)
    | scope digest 16 bytes | HMAC-SHA256 (cursor key from the key ring), first 16 bytes

* **Tamper-evident.** Any change to a cursor fails the HMAC check (constant-time comparison): ``cursor_invalid``.
* **Scoped.** A cursor is bound to the scope (origins, device) it was issued for: using it with another scope is
  ``cursor_invalid``. Origins are never mixed by default: a scope names its origins explicitly.
* **Expiring.** After ``expires_at``; after a deletion or retention run removed changes after its position
  (``feed_floor`` above both the position and the floor when the cursor was issued); or after the store's cursor
  epoch changed (backup restored, cursor key rotated): ``cursor_expired``. The consumer then rebuilds from
  snapshots and continues with a fresh cursor (resynchronisation).
* **Stable pages.** A traversal is bounded by a high watermark fixed at its first page, so concurrent ingestion
  never shifts a page; changes committed later are read by the next traversal. ``change_seq`` is assigned in
  commit order by the single writer, so no change can appear below a position already read.
* **Consistent under deletion.** A page, its watermark and the epoch and floor it is checked against are read in
  one snapshot (``StoreReader.feed_view``), and the next cursor carries that same floor. A deletion committed
  while a page is read is therefore either seen by the check (the cursor expires) or not seen at all (the page
  holds the changes as they were, and the next read sees the raised floor and expires the cursor if anything after
  its position was deleted). No deleted change is skipped without the cursor expiring.
* **Bounded.** ``limit`` is at most ``MAX_LIMIT``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from ..domain.common import DataOrigin
from ..observability import OperationalEvent, log_event
from ..persistence.store import ChangeRow, TelemetryStore

_log = logging.getLogger("auralis_backend.sync")

CURSOR_VERSION: Final = 1
MAX_LIMIT: Final = 500
DEFAULT_LIMIT: Final = 100
_BODY = struct.Struct("<BIQQQQ16s")
_MAC_BYTES: Final = 16

CURSOR_INVALID: Final = "cursor_invalid"
CURSOR_EXPIRED: Final = "cursor_expired"


class CursorError(Exception):
    """The cursor cannot be used. ``cursor_expired`` means: resynchronise from snapshots."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class FeedScope:
    origins: frozenset[DataOrigin]
    device_id: str | None = None

    def __post_init__(self) -> None:
        if not self.origins:
            raise ValueError("a feed scope names at least one origin")

    def digest(self) -> bytes:
        canonical = "v1|" + ",".join(sorted(o.value for o in self.origins)) + "|" + (self.device_id or "*")
        return hashlib.sha256(canonical.encode()).digest()[:16]

    def digest_hex(self) -> str:
        return self.digest().hex()


@dataclass(frozen=True)
class FeedPage:
    changes: list[ChangeRow]
    next_cursor: str
    has_more: bool
    cursor_expires_at: datetime
    high_watermark: int


@dataclass(frozen=True)
class _Cursor:
    epoch: int
    position: int
    high_watermark: int
    floor_at_issue: int
    expires_at: int
    scope: bytes


class ChangeFeedReader:
    def __init__(
        self,
        store: TelemetryStore,
        *,
        ttl: timedelta = timedelta(days=30),
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._ttl = ttl
        self._now = utc_now

    # --------------------------------------------------------------------------------- encoding
    def _mac(self, body: bytes) -> bytes:
        return hmac.new(self._store.cursor_key().material, body, hashlib.sha256).digest()[:_MAC_BYTES]

    def _encode(self, c: _Cursor) -> str:
        body = _BODY.pack(
            CURSOR_VERSION, c.epoch, c.position, c.high_watermark, c.floor_at_issue, c.expires_at, c.scope
        )
        return base64.urlsafe_b64encode(body + self._mac(body)).rstrip(b"=").decode()

    def _decode(self, cursor: str) -> _Cursor:
        if not 16 <= len(cursor) <= 128:  # noqa: PLR2004 - the SyncCursor contract's length bounds
            raise CursorError(CURSOR_INVALID, "malformed cursor")
        try:
            raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        except (binascii.Error, ValueError):
            raise CursorError(CURSOR_INVALID, "malformed cursor") from None
        if len(raw) != _BODY.size + _MAC_BYTES:
            raise CursorError(CURSOR_INVALID, "malformed cursor")
        body, mac = raw[: _BODY.size], raw[_BODY.size :]
        if not hmac.compare_digest(mac, self._mac(body)):
            raise CursorError(CURSOR_INVALID, "cursor authentication failed")
        version, epoch, position, hw, floor, expires, scope = _BODY.unpack(body)
        if version != CURSOR_VERSION:
            raise CursorError(CURSOR_INVALID, "unsupported cursor version")
        return _Cursor(epoch, position, hw, floor, expires, scope)

    # ------------------------------------------------------------------------------------ reading
    def _state(self) -> tuple[int, int]:
        meta = self._store.reader().metadata()
        return int(meta["cursor_epoch"]), int(meta["feed_floor"])

    def _expiry(self) -> int:
        return int((self._now() + self._ttl).timestamp())

    def start(self, scope: FeedScope) -> str:
        """A cursor before the first change of ``scope``."""
        epoch, floor = self._state()
        return self._encode(_Cursor(epoch, 0, 0, floor, self._expiry(), scope.digest()))

    def validate(self, cursor: str, scope: FeedScope) -> _Cursor:
        """The decoded cursor, once it is authentic, of this scope and still valid. A refusal is logged with its code
        only (never the cursor)."""
        try:
            return self._validate(cursor, scope)
        except CursorError as e:
            self._refused(e)
            raise

    @staticmethod
    def _refused(e: CursorError) -> None:
        level = logging.WARNING if e.code == CURSOR_INVALID else logging.INFO
        log_event(_log, OperationalEvent.SYNC_CURSOR_REFUSED, level=level, code=e.code)

    def _validate(self, cursor: str, scope: FeedScope) -> _Cursor:
        c = self._authentic(cursor, scope)
        self._current(c, *self._state())
        return c

    def _authentic(self, cursor: str, scope: FeedScope) -> _Cursor:
        c = self._decode(cursor)
        if not hmac.compare_digest(c.scope, scope.digest()):
            raise CursorError(CURSOR_INVALID, "the cursor belongs to another scope")
        return c

    def _current(self, c: _Cursor, epoch: int, floor: int) -> None:
        """Refuse a cursor that the store's epoch, its lifetime or a deletion has expired."""
        if c.epoch != epoch:
            raise CursorError(CURSOR_EXPIRED, "the store was restored or its cursor key replaced; resynchronise")
        if c.expires_at <= int(self._now().timestamp()):
            raise CursorError(CURSOR_EXPIRED, "the cursor has expired; resynchronise")
        if floor > c.position and floor > c.floor_at_issue:
            raise CursorError(CURSOR_EXPIRED, "changes after this cursor were deleted; resynchronise")

    def read(self, cursor: str, scope: FeedScope, *, limit: int = DEFAULT_LIMIT) -> FeedPage:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
        try:
            c = self._authentic(cursor, scope)
            view = self._store.reader().feed_view(
                after=c.position,
                high_watermark=c.high_watermark,
                origins=scope.origins,
                device_id=scope.device_id,
                limit=limit + 1,
            )
            self._current(c, view.cursor_epoch, view.feed_floor)  # the state of the snapshot the rows came from
        except CursorError as e:
            self._refused(e)
            raise
        hw = view.high_watermark
        has_more = len(view.rows) > limit
        rows = view.rows[:limit]
        position = rows[-1].change_seq if rows else c.position
        if not has_more:
            # Traversal complete up to its watermark: the next read starts a new traversal at the then-current end.
            position, next_hw = max(position, hw), 0
        else:
            next_hw = hw
        expires = self._expiry()
        nxt = _Cursor(c.epoch, position, next_hw, max(c.floor_at_issue, view.feed_floor), expires, c.scope)
        return FeedPage(rows, self._encode(nxt), has_more, datetime.fromtimestamp(expires, UTC), hw)

    def position_of(self, cursor: str, scope: FeedScope) -> int:
        """The change sequence a valid cursor stands at (for durable consumer checkpoints)."""
        return self.validate(cursor, scope).position
