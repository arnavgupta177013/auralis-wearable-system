"""Consent to derive analytics (purpose ``analytics``; application-api-contract.md section 1.4).

The authority is the consent the store holds (``persistence/consent.py``), asked through its register: what the last
transaction committed, in memory, so no request waits for the database to be refused. A successful sign-in, an open
store or an absent record is not consent.

The answer is not yes or no but **which** grant is in force. Work remembers the grant it began under and is only
finished while that same one holds. If the user withdraws and consents again meanwhile, the new consent is for what is
asked from then on; it does not release what was being computed when it was withdrawn.
"""

from __future__ import annotations

from typing import Protocol

from ..domain.application import ConsentPurpose
from ..persistence.consent import ConsentUnavailableError
from ..sessions.service import SessionService


class AnalyticsConsent(Protocol):
    """The consent of the local user, the one identity this gateway serves (ADR-B11)."""

    def grant(self) -> int | None:
        """The revision of the grant in force, or None when there is none. Called on the event loop, before anything is
        read and again before a result is returned: it must answer from memory. An exception refuses the request."""


class StoredConsent:
    """The recorded decision of the local user."""

    def __init__(self, sessions: SessionService) -> None:
        self._sessions = sessions

    def grant(self) -> int | None:
        store = self._sessions.store
        if store is None:
            raise ConsentUnavailableError("no store holds the consent")
        return store.consent.grant(ConsentPurpose.ANALYTICS)
