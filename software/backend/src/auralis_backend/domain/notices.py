"""The consent notices: what the local user is asked to agree to, one text and one version for each purpose.

The version in force is a constant of the release, never a setting, and the only one a grant can name. The texts are
published with their versions as ``contracts/catalogue/consent-notices.json``, so an application shows the text that
belongs to the version it sends.

A changed text needs a new version (``tests/test_consent_notices.py`` pins each text to its version). A grant holds for
the version it was given for only: under another one the purpose has to be asked again, it is never carried over.

The texts state what the software does. They are technical drafts: their wording has not been approved by the project
owner, by a legal adviser or by an ethics committee, and consent in this application is neither the consent of a
research participant nor the approval of a study.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from .application import ConsentPurpose


@dataclass(frozen=True)
class Notice:
    purpose: ConsentPurpose
    version: str
    text: str


def _notice(purpose: ConsentPurpose, version: str, text: str) -> tuple[ConsentPurpose, Notice]:
    return purpose, Notice(purpose, version, text)


NOTICES: Final[dict[ConsentPurpose, Notice]] = dict(
    (
        _notice(
            ConsentPurpose.LOCAL_STORAGE,
            "local-storage-1",
            "The gateway stores what your registered devices send (measurements derived from your body signals, model "
            "results, device status and connection times) and the notes you add, in an encrypted database on this "
            "computer. If you withdraw this consent, recording stops and nothing further is stored. What is already "
            "stored stays until you delete it or the retention period you set has passed.",
        ),
        _notice(
            ConsentPurpose.ANALYTICS,
            "analytics-1",
            "The gateway calculates summaries of your recording sessions and trends over time from the stored records, "
            "on this computer, when an application asks for them. The results are not stored and are not a diagnosis. "
            "If you withdraw this consent, summaries and trends are refused; the stored records stay.",
        ),
        _notice(
            ConsentPurpose.EXPORT,
            "export-1",
            "The gateway may write your stored records to a file when you ask for an export. This release cannot "
            "export yet: your choice is only recorded. If you withdraw this consent, exports are refused.",
        ),
    )
)


def current_version(purpose: ConsentPurpose) -> str:
    return NOTICES[purpose].version
