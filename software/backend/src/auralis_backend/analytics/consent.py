"""Consent to derive analytics (purpose ``analytics``; application-api-contract.md section 1.4).

Whether the local user consented is decided by an ``AnalyticsConsent``. This release stores no consent and serves no
operation that records one, so the authority of the application as it is served, ``NoRecordedConsent``, has nothing to
answer but ``not_asked``, and the analytics operations refuse. That is deliberate: a successful sign-in, an open store
or an absent record is not consent.

An authority can be handed to ``create_app`` in code only. Tests, benchmarks and the demonstration do so for synthetic
records; there is no setting, environment variable or command-line option for it. The milestone that stores consent
records replaces ``NoRecordedConsent`` and nothing else.
"""

from __future__ import annotations

from typing import Final, Literal, Protocol

ConsentStatus = Literal["granted", "withdrawn", "not_asked"]
#: The one answer that permits analytics. Every other value refuses, including one this release does not know.
GRANTED: Final = "granted"


class AnalyticsConsent(Protocol):
    """The consent of the local user, the one identity this gateway serves (ADR-B11)."""

    def status(self) -> ConsentStatus:
        """The status now. Called on the event loop, before anything is read and again before a result is returned: it
        must answer from memory. An exception refuses the request."""


class NoRecordedConsent:
    """No consent was ever recorded."""

    def status(self) -> ConsentStatus:
        return "not_asked"
