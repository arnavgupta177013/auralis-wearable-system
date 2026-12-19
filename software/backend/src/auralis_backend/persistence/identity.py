"""Canonical content of an admitted record: what decides whether two records with one ``record_key`` are the same.

backend-data-contracts.md section 4.1, rule 2, defines a re-delivery as an equal key with "identical canonical
content (the record without provenance)". The gateway's time bounds (``window_end``, ``built``, ``occurred``) are
computed from the receipt instant, exactly like provenance, so they also differ between two deliveries of one
device record; they are excluded with it. What remains is only what the device reported (and the gate's validated
mapping of it), serialised deterministically. The digest is SHA-256 over that serialisation, used for equality
only, never as a record identifier on its own.
"""

from __future__ import annotations

import hashlib
import json
from typing import Final

from ..domain.records import AdmittedRecord

#: Gateway-derived fields excluded from the canonical content.
GATEWAY_DERIVED_FIELDS: Final = frozenset({"provenance", "window_end", "built", "occurred"})


def canonical_content(record: AdmittedRecord) -> bytes:
    doc = record.model_dump(mode="json", exclude=set(GATEWAY_DERIVED_FIELDS))
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def content_digest(record: AdmittedRecord) -> str:
    return hashlib.sha256(canonical_content(record)).hexdigest()
