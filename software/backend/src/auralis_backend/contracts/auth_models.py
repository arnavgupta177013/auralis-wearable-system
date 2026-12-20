"""Authentication and identity models of the application API (ADR-B11; application-api-contract.md section 4.1).

Shared by the served operations (``api/auth.py``) and the contract generator. Credentials appear in exactly two
bodies: the access credential in ``AuthSession`` (the page keeps it in memory) and the ticket in ``RealtimeTicket``
(spent within 30 s). The refresh credential never appears in a body: it travels only in the HttpOnly cookie. The
enrolment code appears only in a request body (``EnrolmentRequest``) and on the gateway console.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..domain.common import ContractModel, UtcTimestamp

ScopeName = Literal["read", "write", "export", "admin"]
CLIENT_ID_PATTERN = r"^cli_[0-9a-f]{24}$"
CLIENT_LABEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$"
CODE_REF_PATTERN = r"^[0-9a-f]{8}$"


class EnrolmentCodeRequest(ContractModel):
    """Ask the gateway to show a one-time enrolment code on its console."""

    label: str = Field(
        pattern=CLIENT_LABEL_PATTERN,
        description="Name of this browser or device as the operator will see it (letters, digits, space, . _ -).",
    )
    scopes: list[ScopeName] | None = Field(
        default=None,
        min_length=1,
        max_length=4,
        description="Requested scopes. Omitted: read, write, export. admin is granted only when requested here, and "
        "the console shows every requested scope to the operator before the code is used.",
    )


class EnrolmentCodeReceipt(ContractModel):
    """The code itself is never returned: it is shown on the gateway console only."""

    code_ref: str = Field(
        pattern=CODE_REF_PATTERN,
        description="Short reference printed beside the code on the console. Show it to the user so they enter "
        "only the code that belongs to this page's request.",
    )
    expires_at: UtcTimestamp = Field(description="The code is single use and expires 5 minutes after issue.")
    delivery: Literal["gateway_console"]


class EnrolmentRequest(ContractModel):
    code: str = Field(
        pattern=r"^aur_ec_[A-Za-z0-9_-]{43}$", description="The one-time code from the gateway console. Single use."
    )


class AuthSession(ContractModel):
    """Result of enrolment and of every refresh. Keep ``access_token`` in memory only (never localStorage,
    sessionStorage, IndexedDB or a URL). The refresh credential is set as an HttpOnly cookie and is not readable by
    the page."""

    access_token: str = Field(pattern=r"^aur_at_[A-Za-z0-9_-]{43}$", description="Send as Authorization: Bearer.")
    token_type: Literal["Bearer"]
    expires_at: UtcTimestamp = Field(description="Access credential expiry (at most 15 minutes after issue).")
    expires_in_s: int = Field(ge=1, le=900, description="Seconds until expires_at, for timers that ignore clocks.")
    scopes: list[ScopeName]
    client_id: str = Field(pattern=CLIENT_ID_PATTERN)
    refresh_expires_at: UtcTimestamp = Field(
        description="The session ends at this time unless refreshed earlier (7 days idle, 30 days at most)."
    )


class AuthClient(ContractModel):
    """An enrolled client (administration). No credential or digest is ever returned."""

    client_id: str = Field(pattern=CLIENT_ID_PATTERN)
    label: str = Field(pattern=CLIENT_LABEL_PATTERN)
    scopes: list[ScopeName]
    origin: str = Field(max_length=255, description="The browser origin the client enrolled from.")
    created_at: UtcTimestamp
    refreshed_at: UtcTimestamp
    refresh_expires_at: UtcTimestamp
    state: Literal["active", "revoked", "expired"]
    revoke_reason: (
        Literal["logout", "refresh_reuse", "admin_revocation", "expired", "state_rollback", "state_unverified"] | None
    )


class LocalIdentity(ContractModel):
    """The local operator of this gateway (single local user in the prototype; no account system)."""

    mode: Literal["local_single_user"]
    authenticated: bool
    token_expires_at: UtcTimestamp | None
    scopes: list[ScopeName]


class RealtimeTicket(ContractModel):
    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{32,64}$", description="Single use; valid for 30 s.")
    expires_at: UtcTimestamp
