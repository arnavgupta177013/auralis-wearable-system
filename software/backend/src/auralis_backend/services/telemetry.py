"""Telemetry services owned by the application: the encrypted store, the ingestion writer and the change-feed
reader, opened and closed together and reported through component readiness.

Readiness is truthful about each part and keeps them apart:

* ``persistence``: ``disabled`` (storage not enabled), ``ready`` (store open and healthy) or ``not_ready`` with the
  store's sub-state (``initializing``, ``degraded``, ``unavailable``, ``recovery_required``, ``closed``). When
  storage is enabled it is required: the application is not ready while its store cannot accept writes.
* ``telemetry_ingestion``: follows the writer (``ready`` while it runs and storage accepts writes).
* ``synchronisation``: the internal change-feed reader; no endpoint exists in this release.
* ``ble_transport``: ``disabled``; physical collection is not authorised in this release. A disconnected or
  incompatible wearable is a device state, never a backend health failure.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..ingestion.service import IngestionConfig, IngestionService
from ..lifecycle import ComponentRegistry, ComponentStatus
from ..observability import OperationalEvent, get_logger, log_event
from ..persistence.store import StorageConfig, StorageError, StorageState, TelemetryStore
from ..security.keys import DpapiProtector, KeyProtector
from ..security.paths import UnsafeStoragePathError, default_storage_dir
from ..settings import Settings
from ..sync.feed import ChangeFeedReader

_log = get_logger(__name__)

#: How long the shutdown waits for reads whose statements it has interrupted (each service waited before).
READ_INTERRUPT_GRACE_S = 1.0

TRANSPORT_DISABLED_DETAIL = (
    "physical BLE discovery, pairing, connection and collection are not authorised in this release; the gateway "
    "runs over synthetic transports only (tests and the demonstration)"
)


def storage_config(settings: Settings) -> StorageConfig:
    return StorageConfig(
        directory=settings.storage_dir or default_storage_dir(),
        max_database_bytes=settings.storage_max_database_bytes,
        min_free_bytes=settings.storage_min_free_bytes,
        backup_count=settings.storage_backup_count,
    )


def ingestion_config(settings: Settings) -> IngestionConfig:
    return IngestionConfig(
        queue_capacity=settings.ingest_queue_capacity,
        batch_max_records=settings.ingest_batch_max_records,
        flush_interval_s=settings.ingest_flush_interval_ms / 1000,
    )


@dataclass
class TelemetryServices:
    settings: Settings
    store: TelemetryStore | None = None
    ingestion: IngestionService | None = None
    feed: ChangeFeedReader | None = None
    open_error: str | None = None

    @classmethod
    def create(cls, settings: Settings) -> TelemetryServices:
        return cls(settings)

    async def start(self, protector: KeyProtector | None = None) -> None:
        """Open the store (on a worker thread: key unprotection, integrity checks and migrations block) and start
        the writer. A failure leaves the application running and not ready; it never falls back to plaintext."""
        if not self.settings.storage_enabled:
            return
        try:
            config = storage_config(self.settings)
        except UnsafeStoragePathError as e:
            self.open_error = e.code
            log_event(_log, OperationalEvent.STORAGE_OPEN_FAILED, level=logging.ERROR, code=e.code)
            return
        store = TelemetryStore(config, protector or DpapiProtector())
        self.store = store
        try:
            report = await asyncio.to_thread(store.open)
        except StorageError as e:
            self.open_error = e.code
            event = (
                OperationalEvent.STORAGE_RECOVERY_REQUIRED
                if store.state is StorageState.RECOVERY_REQUIRED
                else OperationalEvent.STORAGE_OPEN_FAILED
            )
            log_event(_log, event, level=logging.ERROR, code=e.code, state=store.state.value)
            return
        log_event(
            _log,
            OperationalEvent.STORAGE_OPENED,
            created=report.created,
            migrated_from=report.migrated_from,
            rotation_completed=report.rotation_completed,
            rotation_abandoned=report.rotation_abandoned,
        )
        if report.unclean_shutdown:
            log_event(
                _log,
                OperationalEvent.STORAGE_UNCLEAN_SHUTDOWN,
                level=logging.WARNING,
                connections_closed=report.connections_closed_at_recovery,
            )
        self.ingestion = IngestionService(store, ingestion_config(self.settings))
        self.ingestion.start()
        self.feed = ChangeFeedReader(store)

    async def stop(self) -> list[str]:
        """Commit what is queued, then close the store. Returns the parts that did not stop cleanly."""
        unfinished: list[str] = []
        if self.ingestion is not None:
            await self.ingestion.stop(timeout_s=self.settings.shutdown_timeout_s)
            if not self.ingestion.stopped_cleanly:
                unfinished.append("telemetry_ingestion")
        if self.store is not None and self.store.state is not StorageState.CLOSED:
            if self.ingestion is not None and self.ingestion.writer_active:
                # A write that could not finish in time is still running on the writer thread, and Python cannot
                # cancel it. Closing would dispose its connection under it and release the single-instance lock
                # while it may still commit. The store stays open: the process exit ends the (daemon) thread, the
                # transaction is discarded, and the next start records the unclean shutdown.
                log_event(_log, OperationalEvent.STORAGE_CLOSE_DEFERRED, level=logging.ERROR, reason="writer_active")
                unfinished.append("persistence")
                return unfinished
            if not await self._reads_ended(self.store):
                # The same holds for a read: its worker thread still uses a connection of the store.
                log_event(_log, OperationalEvent.STORAGE_CLOSE_DEFERRED, level=logging.ERROR, reason="readers_active")
                unfinished.append("persistence")
                return unfinished
            # Its own thread: the default executor may be full of the very workers a shutdown stopped waiting for.
            with ThreadPoolExecutor(1, thread_name_prefix="auralis-store-close") as closer:
                await asyncio.get_running_loop().run_in_executor(closer, self.store.close)
            log_event(_log, OperationalEvent.STORAGE_CLOSED, state_code=self.store.state_code)
            if self.store.state_code == "close_incomplete":
                unfinished.append("persistence")
        return unfinished

    async def _reads_ended(self, store: TelemetryStore) -> bool:
        """Refuse new reads and interrupt the running ones: every service has drained its own by now, so what is left
        outlived a deadline. Bounded; False when a snapshot is still open (its worker is not in a statement)."""
        if not store.stop_reading():
            return True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(READ_INTERRUPT_GRACE_S, self.settings.shutdown_timeout_s)
        while store.interrupt_reads():  # repeated: a worker may have been between two statements
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.01)
        return True

    def report(self, reg: ComponentRegistry) -> None:
        """Write the current component states into ``reg``."""
        reg.set(
            "ble_transport",
            ComponentStatus.DISABLED,
            required=False,
            detail=TRANSPORT_DISABLED_DETAIL,
            state="physical_collection_not_authorised",
        )
        if not self.settings.storage_enabled:
            off = "storage is not enabled (AURALIS_BACKEND_STORAGE_ENABLED)"
            reg.set("persistence", ComponentStatus.DISABLED, required=False, detail=off, state="disabled")
            reg.set("telemetry_ingestion", ComponentStatus.DISABLED, required=False, detail=off, state="disabled")
            reg.set("synchronisation", ComponentStatus.DISABLED, required=False, detail=off, state="disabled")
            return
        store = self.store
        if store is None:
            state, code = StorageState.UNAVAILABLE, self.open_error or "initializing"
        else:
            state, code = store.state, store.state_code
        healthy = state is StorageState.HEALTHY
        reg.set(
            "persistence",
            ComponentStatus.READY if healthy else ComponentStatus.NOT_READY,
            required=True,
            detail="encrypted store open (SQLCipher, WAL)" if healthy else f"store {state.value}: {code}",
            state=state.value,
        )
        running = self.ingestion is not None and self.ingestion.running
        reg.set(
            "telemetry_ingestion",
            ComponentStatus.READY if running and healthy else ComponentStatus.NOT_READY,
            required=True,
            detail="single writer running" if running else "writer not running",
            state="running" if running else "stopped",
        )
        reg.set(
            "synchronisation",
            ComponentStatus.READY if healthy else ComponentStatus.NOT_READY,
            required=False,
            detail="internal change-feed reader only; no endpoint in this release",
            state="internal_only",
        )
