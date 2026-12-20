"""Credential maintenance commands of the command line (``python -m auralis_backend auth-...``).

auth-status   report the stored credential state: enrolled clients (identifier, label, scopes, origin, times, state),
              the credential revision and whether the rollback anchor agrees. No credential or digest is printed.
auth-reset    delete every enrolled client and refresh digest (``--confirm`` required). The only recovery from a
              credential state that fails validation; every browser must enrol again.

Like the storage commands they need the gateway stopped (the store's single-instance lock) and storage enabled:
with storage disabled the credentials live only in the running gateway's memory and end with it.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from typing import Any

from .auth import repository as repo
from .auth.credentials import AuthPolicy
from .cli_storage import EXIT_FAILED, EXIT_OK, _open, _without_store
from .persistence.store import StorageError
from .security.keys import DpapiProtector, KeyManagementError, KeyProtector
from .security.paths import UnsafeStoragePathError, validate_storage_dir
from .services.telemetry import storage_config
from .settings import Settings


def _print(doc: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n")


def run_auth_command(cmd: str, settings: Settings, args: Any, *, protector: KeyProtector | None = None) -> int:
    if not settings.storage_enabled:
        if cmd == "auth-status":
            _print({"state": "volatile", "detail": "storage is disabled: credentials exist only in a running gateway"})
            return EXIT_OK
        sys.stderr.write("storage_disabled: there is no stored credential state to reset\n")
        return EXIT_FAILED
    if cmd == "auth-reset" and not getattr(args, "confirm", False):
        sys.stderr.write("confirmation_required: auth-reset deletes every enrolled client; repeat with --confirm\n")
        return EXIT_FAILED
    protector = protector or DpapiProtector()
    try:
        config = storage_config(settings)
        validate_storage_dir(config.directory)
        refused = _without_store("storage-status" if cmd == "auth-status" else cmd, config.directory)
        if refused is not None:
            return refused
        store = _open(settings, protector)
        try:
            anchor = repo.CredentialAnchor(config.directory / repo.ANCHOR_NAME)
            return _status(store, anchor) if cmd == "auth-status" else _reset(store, anchor)
        finally:
            store.close()
    except (StorageError, KeyManagementError, UnsafeStoragePathError) as e:
        sys.stderr.write(f"{e.code}: {e}\n")
        return EXIT_FAILED


def _anchor(anchor: repo.CredentialAnchor) -> tuple[int | None, bool]:
    try:
        return anchor.read(), True
    except (repo.AnchorInvalidError, UnsafeStoragePathError):
        return None, False


def _status(store: Any, anchor: repo.CredentialAnchor) -> int:
    policy = AuthPolicy()
    now = datetime.now(UTC)
    anchor_revision, anchor_valid = _anchor(anchor)
    with store.transaction() as conn:
        try:
            revision, clients = repo.load_state(conn)
        except repo.CredentialStateInvalidError as e:
            _print({"state": "credential_state_invalid", "detail": str(e), "recovery": "auth-reset --confirm"})
            return EXIT_FAILED
    active = [c for c in clients if c.state(now, policy) == "active"]
    if not anchor_valid or (anchor_revision is None and active):
        at_next_start = "every active client is revoked (state_unverified)"
    elif anchor_revision is not None and anchor_revision > revision:
        at_next_start = "every active client is revoked (state_rollback)"
    else:
        at_next_start = "consistent"
    _print(
        {
            "state": "valid",
            "credential_revision": revision,
            "anchor_revision": anchor_revision,
            "anchor_valid": anchor_valid,
            # behind: a write failed after a commit; accepted at the next start, but rollback detection of an
            # unexpected database replacement is weaker until a later change writes it (a restore does not need it)
            "anchor_behind": anchor_valid and (anchor_revision or 0) < revision,
            "at_next_start": at_next_start,
            "clients": [
                {
                    "client_id": c.client_id,
                    "label": c.label,
                    "scopes": sorted(s.value for s in c.scopes),
                    "origin": c.origin,
                    "created_at": c.created_at.isoformat(),
                    "refreshed_at": c.refreshed_at.isoformat(),
                    "state": c.state(now, policy),
                    "revoke_reason": c.revoke_reason,
                }
                for c in clients
            ],
        }
    )
    return EXIT_OK


def _reset(store: Any, anchor: repo.CredentialAnchor) -> int:
    with store.transaction() as conn:
        deleted = repo.delete_all(conn)
        revision = repo.revision(conn)
    doc: dict[str, Any] = {
        "deleted_clients": deleted,
        "credential_revision": revision,
        "effect": "every browser must enrol again",
    }
    try:
        anchor.write(revision)
    except (OSError, UnsafeStoragePathError):
        # The database is ahead of the anchor, which the next start accepts; only rollback detection of an
        # unexpected database replacement is weaker until the next credential change rewrites the anchor.
        doc["anchor"] = "not_written"
        doc["anchor_behind"] = True
    _print(doc)
    return EXIT_OK
