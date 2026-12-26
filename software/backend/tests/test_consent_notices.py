"""The consent notices (domain/notices.py): each version stands for one text, for good, and the published catalogue is
what the application accepts."""

from __future__ import annotations

import hashlib
import json

import pytest

import _wire as W
from auralis_backend.contracts.generate import documents
from auralis_backend.contracts.privacy_models import ConsentChange
from auralis_backend.domain.application import ConsentPurpose, ConsentRecord
from auralis_backend.domain.notices import NOTICES, current_version

CATALOGUE = W.REPO / "software" / "backend" / "contracts" / "catalogue" / "consent-notices.json"
#: Version -> digest of its text. A changed text needs a new version here and in ``NOTICES``: the user agreed to the
#: words, so an entry is never edited. Versions that are no longer in force stay listed.
PUBLISHED = {
    "local-storage-1": "882f45808bb6ec79fe4025ca686d8c50a6ae7438f62534f082d6dfe4e2e47d41",
    "analytics-1": "cd415118270a67b3960b0b46c48674571dec8315c85f29815921635db565a78e",
    "export-1": "f808c7d3d33fd469a5938decd2708ca622be06a08620fcc5621044baeade033f",
}


def test_every_purpose_has_its_own_notice():
    assert list(NOTICES) == list(ConsentPurpose)
    assert all(n.purpose is p for p, n in NOTICES.items())
    assert len({n.version for n in NOTICES.values()}) == len(NOTICES)


@pytest.mark.parametrize("purpose", ConsentPurpose)
def test_a_version_stands_for_one_text(purpose):
    n = NOTICES[purpose]
    assert hashlib.sha256(n.text.encode("utf-8")).hexdigest() == PUBLISHED[n.version]


@pytest.mark.parametrize("purpose", ConsentPurpose)
def test_a_version_fits_the_contract(purpose):
    version = current_version(purpose)
    assert version == version.strip()
    assert version.isascii()
    assert ConsentChange(purpose=purpose, policy_version=version).policy_version == version
    ConsentRecord(purpose=purpose, status="granted", policy_version=version, changed_at=None)


def test_the_catalogue_publishes_the_texts_in_force():
    published = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    assert published == json.loads(documents()["catalogue/consent-notices.json"])
    assert {n["purpose"]: (n["policy_version"], n["text"]) for n in published["notices"]} == {
        p.value: (n.version, n.text) for p, n in NOTICES.items()
    }
    assert "not approved" in published["status"]  # the wording is a draft until its owner approves it
