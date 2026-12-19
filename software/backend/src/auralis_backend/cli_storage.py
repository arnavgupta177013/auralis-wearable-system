"""Storage maintenance commands of the command line (``python -m auralis_backend storage-...``).

They run with the gateway stopped: the store's single-instance lock refuses them while a server holds it. Output
is JSON on standard output; failures print a stable code on standard error. Nothing printed contains keys,
identifiers of people or physiological values.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .domain.common import DataOrigin
from .persistence.store import DB_NAME, REPLACED_DIR, StorageError, TelemetryStore, pending_restore, restore_backup
from .security.keys import DpapiProtector, KeyManagementError, KeyProtector
from .security.paths import UnsafeStoragePathError, validate_storage_dir
from .services.telemetry import storage_config
from .settings import Settings

ALL_ORIGINS = frozenset(DataOrigin)
EXIT_OK = 0
EXIT_FAILED = 1


def _print(doc: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n")


def _open(settings: Settings, protector: KeyProtector) -> TelemetryStore:
    store = TelemetryStore(storage_config(settings), protector)
    store.open()
    return store


def run_storage_command(cmd: str, settings: Settings, args: Any, *, protector: KeyProtector | None = None) -> int:
    protector = protector or DpapiProtector()
    try:
        config = storage_config(settings)
        if cmd == "storage-restore":
            _print(restore_backup(config, protector, args.backup))
            return EXIT_OK
        validate_storage_dir(config.directory)
        refused = _without_store(cmd, config.directory)
        if refused is not None:
            return refused
        store = _open(settings, protector)
        try:
            return _run_open(cmd, store, args)
        finally:
            store.close()
    except (StorageError, KeyManagementError, UnsafeStoragePathError) as e:
        sys.stderr.write(f"{e.code}: {e}\n")
        return EXIT_FAILED


def _without_store(cmd: str, directory: Path) -> int | None:
    """The exit code when there is no store to open (an interrupted restore, or none at all), else None."""
    intent = pending_restore(directory)
    if intent is not None:
        doc = {
            "state": "restore_incomplete",
            "detail": "a restore was interrupted; repeat storage-restore",
            "backup": intent["backup"],
            "replaced": f"{REPLACED_DIR}/{intent['set_aside']}",
        }
    elif not (directory / DB_NAME).exists():
        doc = {"state": "absent", "detail": "no gateway store exists in the configured directory"}
    else:
        return None
    if cmd == "storage-status":
        _print(doc)
        return EXIT_OK
    code = "restore_incomplete" if intent is not None else "storage_absent"
    sys.stderr.write(f"{code}: {doc['detail']}\n")
    return EXIT_FAILED


def _run_open(cmd: str, store: TelemetryStore, args: Any) -> int:
    if cmd == "storage-status":
        rd = store.reader()
        meta = rd.metadata()
        _print(
            {
                "state": store.state.value,
                "schema_revision": store.schema_revision(),
                "created_at": meta.get("created_at"),
                "database_bytes": store.database_bytes(),
                "capacity": store.capacity(),
                "records_by_origin": {o.value: rd.record_counts(origins=frozenset({o})) for o in DataOrigin},
                "counters": rd.counters(),
                "integrity": rd.integrity_summary(),
                "backups": [
                    {k: b[k] for k in ("name", "created_at", "reason", "schema_revision", "bytes")}
                    for b in store.list_backups()
                ],
                "incomplete_backups": store.incomplete_backups(),
                "recent_storage_events": [
                    {k: e[k] for k in ("at", "kind", "detail")} for e in rd.storage_events()[-20:]
                ],
            }
        )
    elif cmd == "storage-backup":
        info = store.backup(reason="on_request")
        _print({"backup": info.name, "bytes": info.bytes, "schema_revision": info.schema_revision})
    elif cmd == "storage-rotate-key":
        if args.purpose == "database":
            _print({"rotated": "database", "active_key_id": store.rotate_database_key()})
        else:
            store.rotate_cursor_key()
            _print({"rotated": "cursor", "effect": "issued synchronisation cursors are invalid"})
    elif cmd == "storage-retention":
        cutoff = datetime.now(UTC) - timedelta(days=args.older_than_days)
        counts = store.apply_retention(cutoff)
        _print(
            {
                "deleted": counts,
                "sessions_without_open_connection_last_received_before": cutoff.isoformat(),
                "note": "existing backups still hold the deleted sessions until they are rotated out",
            }
        )
    else:
        raise ValueError(f"unknown storage command {cmd!r}")
    return EXIT_OK
