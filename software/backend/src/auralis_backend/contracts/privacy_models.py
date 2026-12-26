"""Request model of the consent operations (``api/privacy.py``)."""

from __future__ import annotations

from pydantic import Field

from ..domain.application import ConsentPurpose
from ..domain.common import ContractModel


class ConsentChange(ContractModel):
    purpose: ConsentPurpose
    policy_version: str = Field(max_length=32)
