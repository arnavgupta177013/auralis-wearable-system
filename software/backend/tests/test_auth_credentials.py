"""Credential format, server-side representation and lifetimes (auth/credentials.py; ADR-B11 conditions 1, 2, 8, 13,
15, 17)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from auralis_backend.auth import credentials as C
from auralis_backend.auth.credentials import AuthPolicy, CredentialKind, Scope


@pytest.mark.parametrize("kind", list(CredentialKind))
def test_a_credential_carries_256_random_bits_behind_a_purpose_prefix(kind):
    value = C.generate(kind)
    assert value.startswith(f"aur_{kind.value}_")
    random_part = value.removeprefix(f"aur_{kind.value}_")
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", random_part)  # base64url of 32 bytes
    assert len(value) == C.MAX_CREDENTIAL_CHARS
    assert C.well_formed(kind, value)
    assert {C.well_formed(other, value) for other in CredentialKind if other is not kind} == {False}


def test_generated_credentials_do_not_repeat():
    values = {C.generate(CredentialKind.ACCESS) for _ in range(2000)}
    assert len(values) == 2000


def test_the_generator_checks_its_own_output(monkeypatch):
    monkeypatch.setattr(C.secrets, "token_urlsafe", lambda n: "short")
    with pytest.raises(RuntimeError, match="unexpected format"):
        C.generate(CredentialKind.REFRESH)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "aur_at_",
        "aur_at_" + "A" * 42,
        "aur_at_" + "A" * 44,
        "aur_at_" + "A" * 42 + "=",
        "aur_at_" + "A" * 42 + " ",
        "AUR_AT_" + "A" * 43,
        "aur_at_" + "A" * 42 + "\u00e9",
        " aur_at_" + "A" * 43,
    ],
)
def test_malformed_values_are_refused_before_any_lookup(value):
    assert not C.well_formed(CredentialKind.ACCESS, value)


@given(st.text(max_size=80))
def test_arbitrary_text_is_well_formed_only_if_it_has_the_exact_format(text):
    expected = re.fullmatch(r"aur_at_[A-Za-z0-9_-]{43}", text) is not None
    assert C.well_formed(CredentialKind.ACCESS, text) is expected


def test_only_a_domain_separated_digest_is_kept():
    value = C.generate(CredentialKind.REFRESH)
    digest = C.credential_hash(value)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert value not in digest

    assert digest != hashlib.sha256(value.encode()).hexdigest()  # the label separates it from a plain hash
    assert C.credential_hash(value) == digest
    assert C.same_digest(digest, C.credential_hash(value))
    assert not C.same_digest(digest, C.credential_hash(C.generate(CredentialKind.REFRESH)))
    assert C.reference(digest) == digest[:8]


def test_admin_is_never_a_default_scope():
    assert Scope.ADMIN not in C.DEFAULT_SCOPES
    assert {Scope.READ, Scope.WRITE, Scope.EXPORT, Scope.ADMIN} == C.ALL_SCOPES


def test_the_default_policy_has_the_documented_lifetimes():
    p = AuthPolicy()
    assert (p.access_ttl_s, p.refresh_idle_ttl_s, p.refresh_absolute_ttl_s) == (900, 7 * 86400, 30 * 86400)
    assert (p.ticket_ttl_s, p.enrolment_code_ttl_s) == (30, 300)


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("access_ttl_s", 901, "15 minutes"),
        ("access_ttl_s", 0, "15 minutes"),
        ("refresh_idle_ttl_s", 0, "idle lifetime"),
        ("refresh_idle_ttl_s", 31 * 86400, "idle lifetime"),
        ("ticket_ttl_s", 31, "30 s"),
        ("ticket_ttl_s", 0, "30 s"),
        ("enrolment_code_ttl_s", 301, "5 minutes"),
        ("enrolment_code_ttl_s", 0, "5 minutes"),
    ],
)
def test_a_policy_cannot_make_a_credential_long_lived(field, value, match):
    with pytest.raises(ValueError, match=match):
        AuthPolicy(**{field: value})


def test_no_credential_is_hardcoded_in_the_backend_sources():
    """Condition 16: no literal credential in the source tree (format of a real credential)."""

    root = Path(C.__file__).resolve().parents[1]
    pattern = re.compile(r"aur_(?:at|rt|wt|ec)_[A-Za-z0-9_-]{43}")
    offenders = [p.name for p in root.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []
