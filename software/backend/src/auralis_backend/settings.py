"""Typed, validated runtime configuration.

Configuration comes from environment variables with the prefix ``AURALIS_BACKEND_`` (for example
``AURALIS_BACKEND_PORT=8765``) or from keyword arguments in tests. No ``.env`` file is read implicitly. Every value
has a safe default:

* the server binds to a loopback address only. **No setting enables network exposure in this release**: the
  application API authenticates every request (ADR-B11), but TLS for network exposure and the adversarial
  verification of the security milestone are not done, so binding any other interface is refused (ADR-B05,
  ADR-B11 condition 19);
* the bind address must be a loopback IP literal (127.0.0.0/8 or ::1), not a name: ``localhost`` resolves
  through the hosts file and could be redirected;
* no cross-origin access is granted unless explicit origins are listed (never ``*``);
* the interactive API documentation is off (it loads third-party scripts and widens the exposed surface).

Values that cannot be validated are refused at start-up; the application never starts with a partially
understood configuration.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Provisional limits (documented in backend-architecture.md, "Resource limits"); validated by later workloads.
DEFAULT_MAX_REQUEST_BODY_BYTES = 64 * 1024
MAX_REQUEST_BODY_BYTES_CEILING = 1024 * 1024


def is_loopback_address(host: str) -> bool:
    """True only for loopback IP literals (127.0.0.0/8, ::1). Host names are never loopback here: their resolution
    is outside the application's control."""
    try:
        return ipaddress.ip_address(host.removeprefix("[").removesuffix("]")).is_loopback
    except ValueError:
        return False


NETWORK_EXPOSURE_REFUSED = (
    "this release serves the loopback interface only: bind_host must be a loopback IP address (127.0.0.1 or ::1). "
    "Network exposure needs the authentication, authorisation and TLS of the security milestone"
)


#: Prefix of every configuration variable. A variable with this prefix that names no setting is refused.
ENV_PREFIX = "AURALIS_BACKEND_"


class Settings(BaseSettings):
    """Backend configuration. Instances are immutable once validated."""

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid", frozen=True, validate_default=True)

    environment: Literal["development", "test"] = Field(
        default="development",
        description="Deployment profile. Only local development and test profiles exist for the P4 prototype.",
    )
    bind_host: str = Field(
        default="127.0.0.1",
        min_length=1,
        max_length=253,
        description="Loopback IP address to bind (127.0.0.0/8 or ::1). No other interface is allowed in this release.",
    )
    port: int = Field(default=8765, ge=1024, le=65535)
    tls_certfile: Path | None = None
    tls_keyfile: Path | None = None
    trusted_hosts: tuple[str, ...] = Field(
        default=(),
        description="Additional Host header values accepted (DNS-rebinding protection). The bind host, "
        "localhost and the loopback literals are always accepted.",
    )
    cors_allowed_origins: tuple[str, ...] = Field(
        default=(),
        description="Exact browser origins (scheme://host[:port]) allowed cross-origin access, credentialed "
        "(the refresh cookie). Also the only origins from which a browser page can enrol, refresh and open the "
        "real-time stream. Empty: no browser can enrol.",
    )
    expose_api_docs: bool = Field(default=False, description="Serve /docs and /openapi.json at run time.")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"
    max_request_body_bytes: int = Field(
        default=DEFAULT_MAX_REQUEST_BODY_BYTES, ge=1024, le=MAX_REQUEST_BODY_BYTES_CEILING
    )
    shutdown_timeout_s: float = Field(default=10.0, gt=0, le=60)
    ble_minor_version_policy: Literal["known_only", "allow_newer_minor"] = Field(
        default="known_only",
        description="known_only: a protocol minor version newer than the gateway knows is incompatible. "
        "allow_newer_minor: accepted with a warning; only the known fields are interpreted.",
    )
    ble_require_build_identity: bool = Field(
        default=False,
        description="Refuse devices whose firmware reports source digest 0 (built outside the "
        "build tool, so the firmware cannot be tied to a build manifest).",
    )
    ble_allow_synthetic_device_data: bool = Field(
        default=False,
        description="Admit records flagged SYNTHETIC by a device on a physical transport (bench "
        "fixtures). They are always kept apart from physical observations.",
    )

    storage_enabled: bool = Field(
        default=False,
        description="Open the encrypted gateway store at start-up (telemetry ingestion and the internal change "
        "feed need it). Off by default: nothing is written to disk unless enabled.",
    )
    storage_dir: Path | None = Field(
        default=None,
        description="Directory of the gateway store (database, key ring, backups). Default: "
        "%LOCALAPPDATA%\\AURALIS\\backend. Must be local, not a link and not inside a source checkout.",
    )
    storage_max_database_bytes: int = Field(
        default=2 * 1024**3, ge=64 * 1024**2, le=64 * 1024**3, description="Writes stop at this database size."
    )
    storage_min_free_bytes: int = Field(
        default=512 * 1024**2, ge=16 * 1024**2, le=64 * 1024**3, description="Writes stop below this free space."
    )
    storage_backup_count: int = Field(default=3, ge=1, le=20, description="Encrypted backups kept.")
    ingest_queue_capacity: int = Field(default=1024, ge=16, le=65_536)
    ingest_batch_max_records: int = Field(default=64, ge=1, le=1024)
    ingest_flush_interval_ms: int = Field(default=250, ge=1, le=5000)
    bench_usb_serial: bool = Field(
        default=False,
        description=(
            "BENCH ONLY. Start the gateway with the USB serial bench transport: a wearable running the diagnostic "
            "bench firmware on its USB cable, with test fixtures and never a person. Needs the encrypted store and "
            "pyserial (requirements/bench.txt). Physical BLE stays refused."
        ),
    )
    bench_usb_serial_port: str | None = Field(
        default=None,
        max_length=64,
        description="Optional, with bench_usb_serial: the one serial port to use (as the OS names it, e.g. COM5). "
        "Default: probe the Espressif USB ports.",
    )

    @field_validator("bind_host")
    @classmethod
    def _bind_host_is_host_or_ip(cls, v: str) -> str:
        if any(c in v for c in "/\\@ ?#"):
            raise ValueError("bind_host must be a host name or an IP address")
        return v.removeprefix("[").removesuffix("]")

    @field_validator("trusted_hosts")
    @classmethod
    def _trusted_hosts_explicit(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for h in v:
            if not h or "*" in h or any(c in h for c in "/\\@ ?#"):
                raise ValueError(f"trusted host {h!r} must be an explicit host name without wildcards")
        return v

    @field_validator("cors_allowed_origins")
    @classmethod
    def _origins_explicit(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for origin in v:
            if origin == "*" or "*" in origin:
                raise ValueError("wildcard CORS origins are not allowed")
            parts = urlsplit(origin)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"CORS origin {origin!r} must be scheme://host[:port]")
            if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
                raise ValueError(f"CORS origin {origin!r} must not contain a path, query, fragment or credentials")
        return tuple(o.rstrip("/") for o in v)

    @model_validator(mode="before")
    @classmethod
    def _no_unknown_environment_variables(cls, data: Any) -> Any:
        """A misspelt variable would otherwise be ignored silently. Only names are reported, never values."""
        known = {(ENV_PREFIX + name).upper() for name in cls.model_fields}
        unknown = sorted(k for k in os.environ if k.upper().startswith(ENV_PREFIX) and k.upper() not in known)
        if unknown:
            raise ValueError(f"unknown configuration variables: {unknown}")
        return data

    @field_validator("bench_usb_serial_port")
    @classmethod
    def _bench_port_is_a_name(cls, v: str | None) -> str | None:
        if v is not None and (not v or any(c.isspace() or not c.isprintable() for c in v)):
            raise ValueError("bench_usb_serial_port must be a port name such as COM5 or /dev/ttyACM0")
        return v

    @model_validator(mode="after")
    def _bench_link_needs_the_store(self) -> Settings:
        if self.bench_usb_serial_port is not None and not self.bench_usb_serial:
            raise ValueError("bench_usb_serial_port is set but bench_usb_serial is not enabled")
        if self.bench_usb_serial and not self.storage_enabled:
            raise ValueError("bench_usb_serial needs the encrypted store (storage_enabled)")
        return self

    @model_validator(mode="after")
    def _loopback_only_and_tls_files_consistent(self) -> Settings:
        if not is_loopback_address(self.bind_host):
            raise ValueError(NETWORK_EXPOSURE_REFUSED)
        if (self.tls_certfile is None) != (self.tls_keyfile is None):
            raise ValueError("tls_certfile and tls_keyfile must be given together")
        for p in (self.tls_certfile, self.tls_keyfile):
            if p is not None and not p.is_file():
                raise ValueError(f"TLS file {p} does not exist")
        return self

    def accepted_hosts(self) -> list[str]:
        """Host header values accepted by the trusted-host check."""
        hosts = {"localhost", "127.0.0.1", "[::1]", "::1", self.bind_host, *self.trusted_hosts}
        return sorted(hosts)


def load_settings() -> Settings:
    """Settings from the environment (raises pydantic.ValidationError on invalid values)."""
    return Settings()
