"""Request model and query-parameter types of the session history and annotation operations (served;
application-api-contract.md section 1.3). ``AnnotationCreate`` was published in the planned contract first and keeps
its name, fields and constraints; the rules below are the validation the planned contract left open.

Annotation text is kept exactly as sent (no trimming, no Unicode normalisation): it is the user's own note. It must
contain at least one character that is not white space, and no control character except tab, line feed and carriage
return (a NUL or an escape sequence has no meaning in a note and can truncate or disguise it where it is shown). It
may contain anything else, including mark-up and bidirectional text: a client displays it as text, never as HTML.

Timestamps must have the published form (RFC 3339, UTC, ``Z``): a number, a local time or an offset is refused rather
than interpreted.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, BeforeValidator, Field

from ..domain.common import UTC_TIMESTAMP_PATTERN, ContractModel, UtcTimestamp

ANNOTATION_TEXT_MAX: Final = 500
_ALLOWED_CONTROLS: Final = frozenset("\t\n\r")
_UTC_TIMESTAMP: Final = re.compile(UTC_TIMESTAMP_PATTERN, re.ASCII)


def _published_form(value: Any) -> Any:
    text = value.isoformat().replace("+00:00", "Z") if isinstance(value, datetime) else value
    if not isinstance(text, str) or _UTC_TIMESTAMP.fullmatch(text) is None:
        raise ValueError("timestamps are RFC 3339 text in UTC, e.g. 2026-12-01T09:12:00Z")
    return value


def _annotation_text(value: str) -> str:
    if not value.strip():
        raise ValueError("an annotation needs at least one character that is not white space")
    if any(unicodedata.category(c) == "Cc" and c not in _ALLOWED_CONTROLS for c in value):
        raise ValueError("an annotation must not contain control characters other than tab and line breaks")
    return value


#: ``UtcTimestamp`` as a client sends it.
SubmittedTimestamp = Annotated[UtcTimestamp, BeforeValidator(_published_form)]
AnnotationText = Annotated[str, Field(max_length=ANNOTATION_TEXT_MAX), AfterValidator(_annotation_text)]


class AnnotationCreate(ContractModel):
    occurred_at: SubmittedTimestamp | None
    category: Literal["note", "activity", "context"]
    text: AnnotationText
