"""Configuration: safe defaults, loopback-only binding (no network exposure in this release), unsafe values refused."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from auralis_backend.ble.compatibility import CompatibilityPolicy
from auralis_backend.settings import Settings, is_loopback_address


def test_defaults_are_loopback_only_and_closed(monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith("AURALIS_BACKEND_"):
            monkeypatch.delenv(k)
    s = Settings()
    assert s.bind_host == "127.0.0.1"
    assert s.cors_allowed_origins == ()
    assert s.expose_api_docs is False
    assert s.ble_minor_version_policy == "known_only"
    assert s.ble_allow_synthetic_device_data is False
    assert CompatibilityPolicy.from_settings(s) == CompatibilityPolicy()


@pytest.mark.parametrize("host", ["127.0.0.1", "127.8.9.10", "::1", "[::1]"])
def test_loopback_addresses_are_accepted(host):
    assert is_loopback_address(host)
    assert Settings(bind_host=host).bind_host == host.strip("[]")


NON_LOOPBACK = [
    "0.0.0.0",  # noqa: S104 - the input under test
    "192.168.1.20",
    "10.0.0.5",
    "::",
    "fe80::1",
    "::ffff:127.0.0.1",  # IPv4-mapped: not treated as loopback
    "example.org",
    "localhost",  # a name: its resolution is outside the application's control
    "LOCALHOST",
    "localhost.example.org",
]


@pytest.mark.parametrize("host", NON_LOOPBACK)
def test_every_non_loopback_bind_is_refused(host):
    assert not is_loopback_address(host)
    with pytest.raises(ValidationError, match="loopback interface only"):
        Settings(bind_host=host)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20"])  # noqa: S104 - inputs under test
def test_network_exposure_is_refused_even_with_tls_files(tmp_path, host):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("placeholder", encoding="ascii")
    key.write_text("placeholder", encoding="ascii")
    with pytest.raises(ValidationError, match="security milestone"):
        Settings(bind_host=host, tls_certfile=cert, tls_keyfile=key)


def test_the_former_exposure_switch_no_longer_exists(monkeypatch):
    """No setting can enable network exposure; the old variable is refused as unknown, never silently ignored."""
    assert "allow_network_exposure" not in Settings.model_fields
    monkeypatch.setenv("AURALIS_BACKEND_ALLOW_NETWORK_EXPOSURE", "true")
    with pytest.raises(ValidationError, match="AURALIS_BACKEND_ALLOW_NETWORK_EXPOSURE"):
        Settings()
    with pytest.raises(ValidationError):
        Settings(allow_network_exposure=True)  # type: ignore[call-arg]


def test_tls_files_must_be_given_together(tmp_path):
    cert = tmp_path / "c.pem"
    cert.write_text("placeholder", encoding="ascii")
    with pytest.raises(ValidationError, match="together"):
        Settings(tls_certfile=cert)


@pytest.mark.parametrize(
    "origin", ["*", "https://*.example.org", "example.org", "https://a.example/path", "https://u:p@a.example"]
)
def test_unsafe_cors_origins_are_refused(origin):
    with pytest.raises(ValidationError):
        Settings(cors_allowed_origins=(origin,))


def test_explicit_cors_origin_is_normalised():
    assert Settings(cors_allowed_origins=("http://localhost:5173/",)).cors_allowed_origins == ("http://localhost:5173",)


@pytest.mark.parametrize("host", ["*", "a/b", "", "x y", "user@host"])
def test_unsafe_trusted_hosts_are_refused(host):
    with pytest.raises(ValidationError):
        Settings(trusted_hosts=(host,))


@pytest.mark.parametrize("host", ["http://x", "a b", "h@x"])
def test_bind_host_must_be_a_host(host):
    with pytest.raises(ValidationError):
        Settings(bind_host=host)


@pytest.mark.parametrize(
    "kw",
    [
        {"port": 80},
        {"port": 70000},
        {"max_request_body_bytes": 10},
        {"max_request_body_bytes": 10 * 1024 * 1024},
        {"shutdown_timeout_s": 0},
        {"environment": "production"},
        {"log_level": "TRACE"},
        {"unknown_option": True},
        {"ble_minor_version_policy": "anything"},
    ],
)
def test_out_of_range_or_unknown_values_are_refused(kw):
    with pytest.raises(ValidationError):
        Settings(**kw)


def test_environment_variables_are_read_with_the_prefix(monkeypatch):
    monkeypatch.setenv("AURALIS_BACKEND_PORT", "9001")
    monkeypatch.setenv("AURALIS_BACKEND_BLE_MINOR_VERSION_POLICY", "allow_newer_minor")
    s = Settings()
    assert s.port == 9001
    assert CompatibilityPolicy.from_settings(s).minor_version_policy == "allow_newer_minor"


def test_unknown_prefixed_variables_are_refused_by_name_only(monkeypatch):
    monkeypatch.setenv("AURALIS_BACKEND_ALLOW_NETWORK_EXPOSUR", "secret-looking-value")
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert "AURALIS_BACKEND_ALLOW_NETWORK_EXPOSUR" in str(caught.value)
    assert "secret-looking-value" not in str(caught.value)


def test_unrelated_variables_are_ignored(monkeypatch):
    monkeypatch.setenv("AURALIS_OTHER_SETTING", "1")
    assert Settings().port == 8765


def test_settings_are_immutable():
    s = Settings()
    with pytest.raises(ValidationError):
        s.port = 9000  # type: ignore[misc]


def test_accepted_hosts_always_include_loopback_names():
    hosts = Settings(trusted_hosts=("gateway.local",)).accepted_hosts()
    assert {"localhost", "127.0.0.1", "[::1]", "gateway.local"} <= set(hosts)
