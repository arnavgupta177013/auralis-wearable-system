"""Key management for encryption at rest: random keys protected by the operating system, never stored in clear.

Keys
    Every key is 256 random bits from ``secrets.token_bytes`` (the operating system's CSPRNG). Keys have a purpose:
    ``database`` (the SQLCipher key of the store and its backups) and ``cursor`` (the HMAC key that authenticates
    synchronisation cursors). No key is derived from a password, so no key derivation is involved.

Protection
    Each key is stored only in protected form. The protector is the Windows Data Protection API (DPAPI,
    ``CryptProtectData`` in the *current user* scope), called through ``ctypes``: the operating system encrypts and
    authenticates the blob with a secret bound to the user's Windows logon credentials, so the key ring file is useless
    to another user, to an offline copy of the disk without the user's credentials, and to a copy on another
    computer. No cryptographic algorithm is implemented here. On a platform without DPAPI the protector is unavailable
    and the store refuses to open (fail closed; no plaintext fallback exists).

Binding
    The protected plaintext is ``MAGIC || purpose || 0 || key_id || 0 || key``. After unprotecting, the purpose and
    key id inside are compared with the clear envelope, so a rearranged or edited key ring file is detected
    (``key_ring_corrupted``) instead of yielding the wrong key.

Key ring file
    ``keys/key-ring.json`` in the storage directory: a versioned JSON envelope with one entry per key (``key_id``,
    ``purpose``, ``state`` and the base64 protected blob). States: ``active`` (in use), ``pending`` (written before a
    rotation is applied, so a crash in the middle of a rotation can be completed or abandoned), ``retired`` (kept only
    to open backups made before a rotation). The file is replaced atomically.

Leakage
    ``SecretKey`` never prints its material (``repr`` and ``str`` are redacted, pickling is refused). Errors carry a
    stable ``code`` and a message without key material or file content. Keys never appear in settings, environment
    variables, command lines, logs or the database. Python cannot guarantee that copies of a key are wiped from
    process memory; this is a recorded limitation.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import json
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from .paths import atomic_write_bytes, check_file

KEY_BYTES: Final = 32
KEY_RING_FORMAT: Final = "auralis-key-ring"
KEY_RING_VERSION: Final = 1
#: Largest key ring file accepted (a ring holds a handful of entries; anything larger is not ours).
MAX_KEY_RING_BYTES: Final = 64 * 1024
_MAGIC: Final = b"AURALIS-KEY-V1\x00"
_KEY_ID = re.compile(r"^key_[0-9a-f]{24}$")

KeyPurpose = Literal["database", "cursor"]
KeyState = Literal["active", "pending", "retired"]
PURPOSES: Final[tuple[KeyPurpose, ...]] = ("database", "cursor")


class KeyManagementError(RuntimeError):
    """Key material could not be provided. ``code`` is one of the stable codes below; the message is safe to show."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


# Stable codes.
KEY_PROTECTOR_UNAVAILABLE: Final = "key_protector_unavailable"
KEY_RING_MISSING: Final = "key_ring_missing"
KEY_RING_EXISTS: Final = "key_ring_exists"
KEY_RING_CORRUPTED: Final = "key_ring_corrupted"
KEY_UNAVAILABLE: Final = "key_unavailable"
KEY_NOT_FOUND: Final = "key_not_found"
ROTATION_STATE_INVALID: Final = "rotation_state_invalid"


class SecretKey:
    """A key and its identity. The material is reachable only through ``material`` and ``sql_literal``."""

    __slots__ = ("_material", "key_id", "purpose")

    def __init__(self, material: bytes, key_id: str, purpose: KeyPurpose) -> None:
        if len(material) != KEY_BYTES:
            raise KeyManagementError(KEY_RING_CORRUPTED, "a key has the wrong length")
        self._material = bytes(material)
        self.key_id = key_id
        self.purpose = purpose

    @property
    def material(self) -> bytes:
        return self._material

    def sql_literal(self) -> str:
        """The SQLCipher raw-key literal (``"x'<64 hex>'"``): the key is used directly, with no key derivation.
        Only ever passed to the database driver, never formatted into a log or an error."""
        return f"\"x'{self._material.hex()}'\""

    def raw_key_text(self) -> str:
        """The raw-key form for a bound SQL parameter (``ATTACH ... KEY ?``), so the key is not part of SQL text."""
        return f"x'{self._material.hex()}'"

    def __repr__(self) -> str:
        return f"SecretKey(key_id={self.key_id!r}, purpose={self.purpose!r}, material=[redacted])"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("SecretKey cannot be pickled")


class KeyProtector(Protocol):
    """Protects key material with a secret the application does not hold."""

    @property
    def name(self) -> str: ...

    def protect(self, plaintext: bytes) -> bytes: ...

    def unprotect(self, blob: bytes) -> bytes: ...


class _DataBlob(ctypes.Structure):
    _fields_ = (("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char)))


class DpapiProtector:
    """Windows DPAPI in the current-user scope (``CryptProtectData`` / ``CryptUnprotectData``).

    ``entropy`` is an application-specific, non-secret value: another application of the same user calling DPAPI
    without it cannot unprotect the blobs. ``CRYPTPROTECT_UI_FORBIDDEN`` makes a call fail instead of prompting."""

    name: Final = "dpapi_current_user"
    _UI_FORBIDDEN: Final = 0x1

    def __init__(self, entropy: bytes = b"auralis-backend/key-ring/v1") -> None:
        if sys.platform != "win32":
            raise KeyManagementError(KEY_PROTECTOR_UNAVAILABLE, "DPAPI is available on Windows only")
        windll = ctypes.WinDLL  # type: ignore[attr-defined,unused-ignore]  # Windows-only attribute
        self._crypt32 = windll("crypt32", use_last_error=True)
        self._kernel32 = windll("kernel32", use_last_error=True)
        self._entropy = entropy

    @staticmethod
    def _blob(data: bytes) -> tuple[_DataBlob, Any]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(self, fn: Any, data: bytes, *, wipe: bool) -> bytes:
        din, keep_in = self._blob(data)
        ent, keep_ent = self._blob(self._entropy)
        out = _DataBlob()
        ok = fn(ctypes.byref(din), None, ctypes.byref(ent), None, None, self._UI_FORBIDDEN, ctypes.byref(out))
        ctypes.memset(keep_in, 0, len(data))
        del keep_ent
        if not ok:
            raise KeyManagementError(KEY_UNAVAILABLE, "the operating system refused to protect or unprotect a key")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            if wipe:
                ctypes.memset(out.pbData, 0, out.cbData)
            self._kernel32.LocalFree(out.pbData)

    def protect(self, plaintext: bytes) -> bytes:
        return self._call(self._crypt32.CryptProtectData, plaintext, wipe=False)

    def unprotect(self, blob: bytes) -> bytes:
        return self._call(self._crypt32.CryptUnprotectData, blob, wipe=True)


@dataclass(frozen=True)
class _Entry:
    key_id: str
    purpose: KeyPurpose
    state: KeyState
    created_at: str
    blob: bytes

    def to_json(self) -> dict[str, str]:
        return {
            "key_id": self.key_id,
            "purpose": self.purpose,
            "state": self.state,
            "created_at": self.created_at,
            "protected": base64.b64encode(self.blob).decode("ascii"),
        }


def _corrupted(detail: str) -> KeyManagementError:
    return KeyManagementError(KEY_RING_CORRUPTED, detail)


def _parse_entry(raw: object) -> _Entry:
    if not isinstance(raw, dict) or set(raw) != {"key_id", "purpose", "state", "created_at", "protected"}:
        raise _corrupted("a key ring entry has unexpected fields")
    key_id, purpose, state = raw["key_id"], raw["purpose"], raw["state"]
    if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
        raise _corrupted("a key ring entry has an invalid key id")
    if purpose not in PURPOSES or state not in ("active", "pending", "retired"):
        raise _corrupted("a key ring entry has an invalid purpose or state")
    if not isinstance(raw["created_at"], str) or not isinstance(raw["protected"], str):
        raise _corrupted("a key ring entry has invalid field types")
    try:
        blob = base64.b64decode(raw["protected"], validate=True)
    except (binascii.Error, ValueError) as e:
        raise _corrupted("a key ring entry is not valid base64") from e
    return _Entry(key_id, purpose, state, raw["created_at"], blob)


class KeyRing:
    """The protected keys of one storage directory. Every change is written atomically before it takes effect."""

    def __init__(self, path: Path, protector: KeyProtector, entries: list[_Entry]) -> None:
        self.path = path
        self._protector = protector
        self._entries = entries

    # ----------------------------------------------------------------------------------------- loading
    @classmethod
    def exists(cls, path: Path) -> bool:
        check_file(path)
        return path.exists()

    @classmethod
    def initialise(cls, path: Path, protector: KeyProtector) -> KeyRing:
        """Create a ring with one active key per purpose. Refuses to replace an existing ring: an existing database
        could otherwise become undecryptable."""
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cls.exists(path):
            raise KeyManagementError(KEY_RING_EXISTS, "a key ring already exists; it is never replaced")
        ring = cls(path, protector, [])
        for purpose in PURPOSES:
            ring._entries.append(ring._new_entry(purpose, "active"))
        ring._save()
        return ring

    @classmethod
    def load(cls, path: Path, protector: KeyProtector) -> KeyRing:
        if not cls.exists(path):
            raise KeyManagementError(KEY_RING_MISSING, "the key ring does not exist")
        data = path.read_bytes()
        if len(data) > MAX_KEY_RING_BYTES:
            raise _corrupted("the key ring is too large")
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise _corrupted("the key ring is not valid JSON") from e
        if not isinstance(doc, dict) or set(doc) != {"format", "version", "protector", "entries"}:
            raise _corrupted("the key ring envelope has unexpected fields")
        if doc["format"] != KEY_RING_FORMAT or doc["version"] != KEY_RING_VERSION:
            raise _corrupted("unknown key ring format or version")
        if doc["protector"] != protector.name:
            raise KeyManagementError(KEY_UNAVAILABLE, "the key ring was protected by another key protector")
        if not isinstance(doc["entries"], list):
            raise _corrupted("the key ring entries are not a list")
        entries = [_parse_entry(e) for e in doc["entries"]]
        if len({e.key_id for e in entries}) != len(entries):
            raise _corrupted("the key ring has duplicate key ids")
        for purpose in PURPOSES:
            states = [e.state for e in entries if e.purpose == purpose]
            if states.count("active") != 1 or states.count("pending") > 1:
                raise _corrupted(f"the key ring must hold one active {purpose} key")
        return cls(path, protector, entries)

    # ------------------------------------------------------------------------------------------ access
    def _new_entry(self, purpose: KeyPurpose, state: KeyState) -> _Entry:
        key_id = f"key_{secrets.token_hex(12)}"
        material = secrets.token_bytes(KEY_BYTES)
        blob = self._protector.protect(_MAGIC + purpose.encode() + b"\x00" + key_id.encode() + b"\x00" + material)
        created = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        return _Entry(key_id, purpose, state, created, blob)

    def _open(self, e: _Entry) -> SecretKey:
        plain = self._protector.unprotect(e.blob)
        expected = _MAGIC + e.purpose.encode() + b"\x00" + e.key_id.encode() + b"\x00"
        if not plain.startswith(expected) or len(plain) != len(expected) + KEY_BYTES:
            raise _corrupted("a protected key does not match its key ring entry")
        return SecretKey(plain[len(expected) :], e.key_id, e.purpose)

    def _one(self, purpose: KeyPurpose, state: KeyState) -> _Entry | None:
        found = [e for e in self._entries if e.purpose == purpose and e.state == state]
        return found[0] if found else None

    def active(self, purpose: KeyPurpose) -> SecretKey:
        e = self._one(purpose, "active")
        if e is None:  # load() guarantees one; defensive for a ring mutated in memory
            raise _corrupted(f"no active {purpose} key")
        return self._open(e)

    def pending(self, purpose: KeyPurpose) -> SecretKey | None:
        e = self._one(purpose, "pending")
        return None if e is None else self._open(e)

    def by_id(self, key_id: str) -> SecretKey:
        for e in self._entries:
            if e.key_id == key_id:
                return self._open(e)
        raise KeyManagementError(KEY_NOT_FOUND, "no key with that id in the key ring")

    def key_ids(self, purpose: KeyPurpose) -> dict[str, KeyState]:
        return {e.key_id: e.state for e in self._entries if e.purpose == purpose}

    # ---------------------------------------------------------------------------------------- rotation
    def begin_rotation(self, purpose: KeyPurpose) -> SecretKey:
        """Write a new ``pending`` key to disk before it is used anywhere. A crash afterwards leaves the active
        key valid and the pending key unused, which ``abandon_rotation`` or ``complete_rotation`` resolves."""
        if self._one(purpose, "pending") is not None:
            raise KeyManagementError(ROTATION_STATE_INVALID, f"a {purpose} key rotation is already pending")
        e = self._new_entry(purpose, "pending")
        self._entries.append(e)
        self._save()
        return self._open(e)

    def complete_rotation(self, purpose: KeyPurpose) -> None:
        """Promote the pending key and retire the previous active one (kept for backups made before)."""
        pending = self._one(purpose, "pending")
        if pending is None:
            raise KeyManagementError(ROTATION_STATE_INVALID, f"no {purpose} key rotation is pending")
        self._entries = [
            _Entry(e.key_id, e.purpose, "retired", e.created_at, e.blob)
            if e.purpose == purpose and e.state == "active"
            else _Entry(e.key_id, e.purpose, "active", e.created_at, e.blob)
            if e is pending
            else e
            for e in self._entries
        ]
        self._save()

    def abandon_rotation(self, purpose: KeyPurpose) -> None:
        self._entries = [e for e in self._entries if not (e.purpose == purpose and e.state == "pending")]
        self._save()

    def drop_retired(self, purpose: KeyPurpose, keep: set[str]) -> list[str]:
        """Remove retired keys no longer referenced (``keep``: key ids still needed, e.g. by retained backups)."""
        dropped = [
            e.key_id for e in self._entries if e.purpose == purpose and e.state == "retired" and e.key_id not in keep
        ]
        if dropped:
            self._entries = [e for e in self._entries if e.key_id not in dropped]
            self._save()
        return dropped

    def _save(self) -> None:
        doc = {
            "format": KEY_RING_FORMAT,
            "version": KEY_RING_VERSION,
            "protector": self._protector.name,
            "entries": [e.to_json() for e in self._entries],
        }
        atomic_write_bytes(self.path, (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
