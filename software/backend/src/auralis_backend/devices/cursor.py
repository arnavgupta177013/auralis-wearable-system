"""Opaque page cursors of ``list_devices`` and, through ``encode_position``, of the session lists (the sync feed's
mechanism: base64url, HMAC with the key ring's cursor key, bound to its scope and the store's cursor epoch).

Layout::

    version u8 | epoch u32 | expires_at u64 (unix s) | order key i64 (registered_us) | row id u64
    | scope digest 16 bytes | HMAC-SHA256 (cursor key), first 16 bytes

* **Tamper-evident and scoped.** A changed cursor, or one used by another client or with other resource access,
  fails the HMAC or the scope check: ``cursor_invalid`` (400).
* **Expiring.** After 24 hours, or once the store's cursor epoch changed (a backup was restored or the cursor key
  rotated): ``cursor_expired`` (410); the client starts again from the first page.
* **Consistency.** Pages follow a keyset position on a key fixed at registration (registered, row id), not an
  offset: a traversal lists every device registered before it started exactly once, whatever the devices do
  meanwhile (activity changes ``last_seen_at``, which is not part of the key). A device registered during the
  traversal sorts before the first page and is not listed by it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from typing import Final

from ..persistence.devices import SortKey, parse_time
from ..persistence.store import iso

CURSOR_VERSION: Final = 1
CURSOR_LIFETIME: Final = timedelta(hours=24)
_BODY = struct.Struct("<BIQqQ16s")
_MAC_BYTES: Final = 16
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class DeviceCursorError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def scope_digest(client_id: str, devices: frozenset[str] | None) -> bytes:
    """The scope a cursor is valid for: the client and its accessible device set."""
    access = "*" if devices is None else ",".join(sorted(devices))
    return hashlib.sha256(f"devices-v1|{client_id}|{access}".encode()).digest()[:16]


def _us(text: str) -> int:
    return (parse_time(text) - _EPOCH) // timedelta(microseconds=1)


def _text(us: int) -> str:
    return iso(_EPOCH + timedelta(microseconds=us))


def encode(key: bytes, epoch: int, position: SortKey, scope: bytes, now: datetime) -> str:
    return encode_position(key, epoch, (_us(position.registered_at), position.pk), scope, now)


def decode(key: bytes, epoch: int, cursor: str, scope: bytes, now: datetime) -> SortKey:
    registered_us, pk = decode_position(key, epoch, cursor, scope, now)
    return SortKey(_text(registered_us), pk)


def encode_position(key: bytes, epoch: int, position: tuple[int, int], scope: bytes, now: datetime) -> str:
    """A cursor of any keyset of (signed 64-bit key, row id); ``scope`` must name the list it belongs to."""
    expires = int((now + CURSOR_LIFETIME - _EPOCH).total_seconds())
    body = _BODY.pack(CURSOR_VERSION, epoch, expires, *position, scope)
    mac = hmac.new(key, body, hashlib.sha256).digest()[:_MAC_BYTES]
    return base64.urlsafe_b64encode(body + mac).rstrip(b"=").decode("ascii")


def decode_position(key: bytes, epoch: int, cursor: str, scope: bytes, now: datetime) -> tuple[int, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    except (binascii.Error, ValueError):
        raise DeviceCursorError("cursor_invalid") from None
    if len(raw) != _BODY.size + _MAC_BYTES:
        raise DeviceCursorError("cursor_invalid")
    body, mac = raw[: _BODY.size], raw[_BODY.size :]
    if not hmac.compare_digest(mac, hmac.new(key, body, hashlib.sha256).digest()[:_MAC_BYTES]):
        raise DeviceCursorError("cursor_invalid")
    version, cur_epoch, expires, major, pk, cur_scope = _BODY.unpack(body)
    if version != CURSOR_VERSION or not hmac.compare_digest(cur_scope, scope):
        raise DeviceCursorError("cursor_invalid")
    if cur_epoch != epoch or (now - _EPOCH).total_seconds() >= expires:
        raise DeviceCursorError("cursor_expired")
    return major, pk
