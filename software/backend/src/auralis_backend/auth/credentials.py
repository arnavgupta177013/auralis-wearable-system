"""Application credentials (ADR-B11): generation, format, server-side representation and lifetimes.

Every credential is an opaque random value: ``aur_<kind>_`` followed by 43 base64url characters that encode 256 bits
from ``secrets.token_urlsafe`` (the operating system's CSPRNG, condition 1). The prefix carries no secret; it names
the credential's purpose so that a credential presented for another purpose is refused before any lookup, and so
that a leaked value can be recognised (and redacted) wherever it appears.

=========  ======  ===========================================================================  ====================
kind       prefix  use                                                                          lifetime
=========  ======  ===========================================================================  ====================
access     ``at``  ``Authorization: Bearer`` on every application request; held in memory only  15 min
refresh    ``rt``  renews the access credential; HttpOnly cookie; rotated on every use          7 d idle, 30 d total
ticket     ``wt``  opens the WebSocket (``?ticket=``); single use, bound to client and origin   30 s
enrolment  ``ec``  one-time code shown on the gateway console; exchanged for the first pair     5 min
=========  ======  ===========================================================================  ====================

The backend never stores a credential: it stores ``credential_hash`` (SHA-256 over a domain-separation label and the
value, condition 8). A fast hash is sufficient because each value carries 256 bits of entropy: there is nothing to
guess and no password to stretch, so a key-derivation function would add cost without security. Lookups are by hash
(the hash of a guess reveals nothing about stored values); where two digests are compared directly the comparison is
constant-time (``hmac.compare_digest``).

The lifetimes are the provisional values of ADR-B11 and are fixed in code (``AuthPolicy``), not settings: a lifetime
is a security property, and a configuration typo must not be able to make a credential long-lived (condition 17).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Scope(StrEnum):
    """What a credential may do (application-api-contract.md section 4.2). Scopes do not imply one another."""

    READ = "read"
    WRITE = "write"
    EXPORT = "export"
    ADMIN = "admin"


ALL_SCOPES: Final = frozenset(Scope)
#: Granted to an enrolment that names no scopes. ``admin`` is never granted by default (condition 4).
DEFAULT_SCOPES: Final = frozenset({Scope.READ, Scope.WRITE, Scope.EXPORT})


class CredentialKind(StrEnum):
    ACCESS = "at"
    REFRESH = "rt"
    TICKET = "wt"
    ENROLMENT = "ec"


#: Random bytes per credential (256 bits, ADR-B11 condition 1).
CREDENTIAL_BYTES: Final = 32
#: Length of the random part: base64url of 32 bytes without padding.
_RANDOM_CHARS: Final = 43
_FORMAT: Final = {kind: re.compile(rf"^aur_{kind.value}_[A-Za-z0-9_-]{{{_RANDOM_CHARS}}}$") for kind in CredentialKind}
#: Longest credential value (prefix and random part); anything longer is refused before parsing.
MAX_CREDENTIAL_CHARS: Final = len("aur_xx_") + _RANDOM_CHARS
_HASH_LABEL: Final = b"auralis-credential-v1\x00"
#: Upper bounds of the lifetimes (ADR-B11 conditions 2, 13, 15); ``AuthPolicy`` refuses longer values.
MAX_ACCESS_TTL_S: Final = 15 * 60
MAX_TICKET_TTL_S: Final = 30
MAX_ENROLMENT_CODE_TTL_S: Final = 5 * 60
#: Bounds of ``AuthPolicy.max_refresh_generations``: at least one rotation; bounded storage per client.
MIN_REFRESH_GENERATIONS: Final = 2
MAX_REFRESH_GENERATIONS: Final = 65536


def generate(kind: CredentialKind) -> str:
    """A new credential of ``kind`` (256 random bits)."""
    value = f"aur_{kind.value}_{secrets.token_urlsafe(CREDENTIAL_BYTES)}"
    if not _FORMAT[kind].fullmatch(value):  # token_urlsafe(32) always yields 43 characters; checked, not assumed
        raise RuntimeError("credential generator produced an unexpected format")
    return value


def well_formed(kind: CredentialKind, value: str | None) -> bool:
    """True when ``value`` has the exact format of a ``kind`` credential (no lookup is made otherwise)."""
    return value is not None and len(value) == MAX_CREDENTIAL_CHARS and _FORMAT[kind].fullmatch(value) is not None


def credential_hash(value: str) -> str:
    """The stored representation of a credential: hex SHA-256 over a domain-separation label and the value."""
    return hashlib.sha256(_HASH_LABEL + value.encode("ascii")).hexdigest()


def same_digest(a: str, b: str) -> bool:
    """Constant-time comparison of two credential digests."""
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


def reference(digest: str) -> str:
    """A short, non-secret reference to a credential for operators (the first 8 hex digits of its digest). It cannot
    be used to recover or present the credential."""
    return digest[:8]


@dataclass(frozen=True)
class AuthPolicy:
    """Lifetimes and bounds of the credential state (provisional values of ADR-B11; documented in
    backend-security-threat-model.md and application-api-contract.md)."""

    access_ttl_s: int = 15 * 60
    refresh_idle_ttl_s: int = 7 * 24 * 3600
    refresh_absolute_ttl_s: int = 30 * 24 * 3600
    ticket_ttl_s: int = 30
    enrolment_code_ttl_s: int = 5 * 60
    #: A refresh is refused while the wall clock reads more than this before the family's last issuance: the clock
    #: was set back, so expiry cannot be judged (refused, never extended).
    clock_rollback_tolerance_s: int = 300
    #: Active (enrolled, not revoked, not expired) clients at one time.
    max_clients: int = 16
    #: Unexpired access credentials per client; a new one retires the oldest.
    max_access_per_client: int = 8
    #: Outstanding WebSocket tickets (all clients).
    max_tickets: int = 64
    #: Outstanding enrolment codes.
    max_enrolment_codes: int = 4
    #: Refresh credentials one client (one family) is issued over its whole life, the first included. Every one of
    #: them is kept, as a digest, until the family has ended, so a rotated-out credential is recognised as a reuse at
    #: any point of the family's life (ADR-B11 condition 7). A refresh presented at this many generations ends the
    #: family (``rotation_limit``; the browser enrols again), which bounds the stored digests per client. 8 192 covers
    #: the 30-day absolute lifetime at one renewal every 14 minutes (3 086) with room for about 170 page loads a day.
    #: Active families hold at most ``max_clients`` x this many digests; an ended family keeps only its last digest
    #: until it is deleted ``ended_client_retention_s`` after it ended.
    max_refresh_generations: int = 8192
    #: Revoked or expired clients are deleted from storage this long after they ended.
    ended_client_retention_s: int = 7 * 24 * 3600
    #: Interval of the background cleanup (expired codes, tickets, access credentials; storage purge).
    cleanup_interval_s: float = 60.0

    def __post_init__(self) -> None:
        if not 0 < self.access_ttl_s <= MAX_ACCESS_TTL_S:
            raise ValueError("access credentials live at most 15 minutes (ADR-B11 condition 2)")
        if not 0 < self.refresh_idle_ttl_s <= self.refresh_absolute_ttl_s:
            raise ValueError("refresh idle lifetime must be positive and within the absolute lifetime")
        if not 0 < self.ticket_ttl_s <= MAX_TICKET_TTL_S:
            raise ValueError("tickets live at most 30 s (ADR-B11 condition 13)")
        if not 0 < self.enrolment_code_ttl_s <= MAX_ENROLMENT_CODE_TTL_S:
            raise ValueError("enrolment codes live at most 5 minutes (ADR-B11 condition 15)")
        if not MIN_REFRESH_GENERATIONS <= self.max_refresh_generations <= MAX_REFRESH_GENERATIONS:
            raise ValueError("a refresh family holds between 2 and 65 536 generations (bounded storage)")
