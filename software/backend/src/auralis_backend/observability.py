"""Structured, privacy-aware operational logging.

Conventions (backend-architecture.md, "Observability"):

* every operational log line is one event with a stable dotted name (``OperationalEvent``) and flat fields;
* the JSON formatter writes one object per line: ``ts`` (UTC, ISO 8601), ``level``, ``logger``, ``event``,
  ``correlation_id`` (when a request is in progress) and ``fields``;
* logs are operational records, never a second physiological database: field names that carry physiological
  values, credentials or personal identifiers are redacted by ``RedactionFilter`` whatever the caller passes.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import traceback
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import PurePath
from types import TracebackType
from typing import Any, Final

correlation_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("auralis_correlation_id", default=None)

REDACTED: Final = "[redacted]"

#: Field names whose values are never logged (credentials, tokens, personal identifiers).
SECRET_FIELD_PATTERN: Final = re.compile(
    r"(authorization|password|passwd|secret|token|cookie|api[_-]?key|credential|private[_-]?key|session[_-]?key"
    r"|email|phone|person|address|ticket|enrolment[_-]?code|bearer|label)",
    re.IGNORECASE,
)

#: Application credentials (``auth.credentials``) are recognisable by their prefix; any value that contains one is
#: redacted whatever its field name, so a credential that reaches a log line by mistake is still never written.
CREDENTIAL_VALUE_PATTERN: Final = re.compile(r"aur_(?:at|rt|wt|ec)_[A-Za-z0-9_-]*")

#: Field names that carry physiological values or model outputs. Operational logs never contain them.
PHYSIOLOGICAL_FIELDS: Final = frozenset(
    {
        "logit",
        "threshold",
        "score",
        "hr_mean_bpm",
        "hr",
        "heart_rate",
        "eda_slope_rel",
        "scr_count_rel",
        "ppg_quality",
        "ppg_beats",
        "ppg_rate_hz",
        "eda_mean_us",
        "eda_range_us",
        "motion_sd_g",
        "skin_temp_c",
        "features",
        "signal",
        "decision",
        "window_alert",
        "smoothed_alert",
        "raw_ppg",
        "raw_eda",
        "body",
        "payload",
    }
)


class OperationalEvent(StrEnum):
    """Stable names of operational log events. Later milestones add their events here, never ad-hoc strings."""

    APP_STARTING = "app.starting"
    APP_STARTED = "app.started"
    APP_STOPPING = "app.stopping"
    APP_STOPPED = "app.stopped"
    APP_EXIT = "app.exit"
    COLLECTOR_STARTUP_OBJECTS = "collector.startup_objects"
    COLLECTOR_RELEASE_WITHHELD = "collector.release_withheld"
    HTTP_REQUEST = "http.request"
    HTTP_REJECTED = "http.rejected"
    UNHANDLED_EXCEPTION = "app.unhandled_exception"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED_AT_SHUTDOWN = "task.cancelled_at_shutdown"
    BLE_DEVICE_DISCOVERED = "ble.device_discovered"
    BLE_CONNECTION_ATTEMPT = "ble.connection_attempt"
    BLE_COMPATIBILITY_ASSESSED = "ble.compatibility_assessed"
    BLE_COMPATIBILITY_REJECTED = "ble.compatibility_rejected"
    BLE_SESSION_STREAMING = "ble.session_streaming"
    BLE_SESSION_FAULTED = "ble.session_faulted"
    BLE_DISCONNECTED = "ble.disconnected"
    BLE_RECONNECT_SCHEDULED = "ble.reconnect_scheduled"
    BLE_PROTOCOL_ERROR = "ble.protocol_error"
    BLE_RECORD_REJECTED = "ble.record_rejected"
    BLE_SEQUENCE_GAP = "ble.sequence_gap"
    BLE_PRE_ADMISSION_OVERFLOW = "ble.pre_admission_overflow"
    BLE_CALLBACK_OVERFLOW = "ble.callback_overflow"
    BLE_RECONNECT_ABANDONED = "ble.reconnect_abandoned"
    GATEWAY_STARTED = "gateway.started"
    GATEWAY_STOPPED = "gateway.stopped"
    QUEUE_SATURATED = "queue.saturated"
    PERSIST_FAILED = "persist.failed"
    PERSIST_RECOVERED = "persist.recovered"
    PERSIST_CARRY_DISCARDED = "persist.carry_discarded"
    RECORDING_REFUSED = "recording.refused"
    STORAGE_OPENED = "storage.opened"
    STORAGE_OPEN_FAILED = "storage.open_failed"
    STORAGE_RECOVERY_REQUIRED = "storage.recovery_required"
    STORAGE_UNCLEAN_SHUTDOWN = "storage.unclean_shutdown"
    STORAGE_CLOSED = "storage.closed"
    STORAGE_CLOSE_DEFERRED = "storage.close_deferred"
    STORAGE_BACKUP_WRITTEN = "storage.backup_written"
    STORAGE_KEY_ROTATED = "storage.key_rotated"
    SYNC_CURSOR_REFUSED = "sync.cursor_refused"
    AUTH_READY = "auth.ready"
    AUTH_UNAVAILABLE = "auth.unavailable"
    AUTH_STOPPED = "auth.stopped"
    AUTH_ENROLMENT_CODE_ISSUED = "auth.enrolment_code_issued"
    AUTH_CLIENT_ENROLLED = "auth.client_enrolled"
    AUTH_SESSION_REFRESHED = "auth.session_refreshed"
    AUTH_REFRESH_REUSE_DETECTED = "auth.refresh_reuse_detected"
    AUTH_CLIENT_REVOKED = "auth.client_revoked"
    AUTH_DENIED = "auth.denied"
    AUTH_RATE_LIMITED = "auth.rate_limited"
    AUTH_TICKET_ISSUED = "auth.ticket_issued"
    AUTH_TICKET_CONSUMED = "auth.ticket_consumed"
    AUTH_TICKET_REFUSED = "auth.ticket_refused"
    AUTH_STATE_ROLLBACK_DETECTED = "auth.state_rollback_detected"
    AUTH_PERSISTENCE_FAILED = "auth.persistence_failed"
    AUTH_ANCHOR_WRITE_FAILED = "auth.anchor_write_failed"
    AUTH_REVOCATION_PENDING = "auth.revocation_pending"
    AUTH_CLEANUP = "auth.cleanup"
    AUTH_OVERLOADED = "auth.overloaded"
    DEVICE_SCAN_STARTED = "device.scan_started"
    DEVICE_SCAN_COMPLETED = "device.scan_completed"
    DEVICE_SCAN_FAILED = "device.scan_failed"
    DEVICE_CANDIDATES_EXPIRED = "device.candidates_expired"
    DEVICE_REGISTERED = "device.registered"
    DEVICE_REGISTRATION_REFUSED = "device.registration_refused"
    DEVICE_UPDATED = "device.updated"
    DEVICE_REVOKED = "device.revoked"
    DEVICE_CONNECTION_REQUESTED = "device.connection_requested"
    DEVICE_CONNECTION_REFUSED = "device.connection_refused"
    DEVICE_DISCONNECTED = "device.disconnected"
    BENCH_PORT_SELECTED = "bench.port_selected"
    DEVICE_ACCESS_DENIED = "device.access_denied"
    DEVICE_PERSISTENCE_FAILED = "device.persistence_failed"
    DEVICE_SERVICE_STOPPED = "device.service_stopped"
    IDEMPOTENCY_REPLAYED = "idempotency.replayed"
    IDEMPOTENCY_KEY_REUSED = "idempotency.key_reused"
    IDEMPOTENCY_CLEANUP = "idempotency.cleanup"
    SESSION_ACCESS_DENIED = "session.access_denied"
    SESSION_PERSISTENCE_FAILED = "session.persistence_failed"
    SESSION_SERVICE_STOPPED = "session.service_stopped"
    ANNOTATION_CREATED = "annotation.created"
    ANNOTATION_REFUSED = "annotation.refused"
    ANALYTICS_CONSENT_REQUIRED = "analytics.consent_required"
    ANALYTICS_CONSENT_FAILED = "analytics.consent_failed"
    PRIVACY_CONSENT_CHANGED = "privacy.consent_changed"
    PRIVACY_CHANGE_REFUSED = "privacy.change_refused"
    PRIVACY_PERSISTENCE_FAILED = "privacy.persistence_failed"
    PRIVACY_WITHDRAWAL_UNPROTECTED = "privacy.withdrawal_unprotected"
    PRIVACY_RETENTION_REPLACED = "privacy.retention_replaced"
    PRIVACY_SERVICE_STOPPED = "privacy.service_stopped"
    RETENTION_APPLIED = "retention.applied"
    RETENTION_FAILED = "retention.failed"
    RETENTION_SKIPPED = "retention.skipped"


def _redact_value(key: str, value: Any) -> Any:
    if key in PHYSIOLOGICAL_FIELDS or SECRET_FIELD_PATTERN.search(key):
        return REDACTED
    if isinstance(value, dict):
        return {k: _redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(key, v) for v in value]
    if isinstance(value, str) and CREDENTIAL_VALUE_PATTERN.search(value):
        return CREDENTIAL_VALUE_PATTERN.sub(REDACTED, value)
    return value


def redact_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``fields`` with sensitive and physiological values replaced by ``[redacted]`` (recursively)."""
    return {k: _redact_value(k, v) for k, v in fields.items()}


def exception_frames(tb: TracebackType | None, limit: int = 20) -> list[str]:
    """``file.py:line function`` of the innermost frames. Exception messages, source lines and directories are
    never logged: a message may carry submitted or physiological values and a path may carry a user name."""
    return [f"{PurePath(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(tb)[-limit:]]


class RedactionFilter(logging.Filter):
    """Redacts the structured fields of every record; installed on the handler so no caller can bypass it."""

    def filter(self, record: logging.LogRecord) -> bool:
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            record.fields = redact_fields(fields)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        doc: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        cid = getattr(record, "correlation_id", None) or correlation_id_var.get()
        if cid:
            doc["correlation_id"] = cid
        fields = getattr(record, "fields", None)
        if fields:
            doc["fields"] = fields
        if record.exc_info and record.exc_info[0] is not None:
            doc["exception_type"] = record.exc_info[0].__name__
            doc["frames"] = exception_frames(record.exc_info[2])
        return json.dumps(doc, default=str, sort_keys=True)


class TextFormatter(logging.Formatter):
    """Human-readable single-line format for interactive development."""

    def format(self, record: logging.LogRecord) -> str:
        base = (
            f"{datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec='milliseconds')} "
            f"{record.levelname:<7} {record.name} {record.getMessage()}"
        )
        cid = getattr(record, "correlation_id", None) or correlation_id_var.get()
        if cid:
            base += f" cid={cid}"
        fields = getattr(record, "fields", None)
        if fields:
            base += " " + " ".join(f"{k}={v}" for k, v in sorted(fields.items()))
        if record.exc_info and record.exc_info[0] is not None:
            base += f" exception_type={record.exc_info[0].__name__} frames={exception_frames(record.exc_info[2])}"
        return base


ROOT_LOGGER_NAME: Final = "auralis_backend"
_HANDLER_MARK: Final = "_auralis_handler"


def configure_logging(level: str = "INFO", fmt: str = "json", stream: Any = None) -> logging.Logger:
    """Configure the backend logger tree (idempotent: replaces the handler it installed before).

    Only the ``auralis_backend`` logger tree is configured; propagation to the root logger is off so third-party
    handlers never receive (and never format) backend records."""
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for h in list(logger.handlers):
        if getattr(h, _HANDLER_MARK, False):
            logger.removeHandler(h)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(RedactionFilter())
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    """A logger inside the backend tree (``name`` is a module name such as ``auralis_backend.app``)."""
    if not name.startswith(ROOT_LOGGER_NAME):
        name = f"{ROOT_LOGGER_NAME}.{name}"
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger, event: OperationalEvent, level: int = logging.INFO, exc_info: bool = False, **fields: Any
) -> None:
    """Log one operational event with structured fields (redacted by the handler's filter)."""
    logger.log(level, event.value, extra={"fields": fields}, exc_info=exc_info)
