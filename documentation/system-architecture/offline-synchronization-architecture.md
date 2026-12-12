# Offline operation and synchronisation

| item | value |
|---|---|
| status | **design**. Contracts implemented (`SyncState`, `ChangeFeed`, `DataGap`, `SyncCursor`); services planned for the gateway, ingestion and persistence milestone |
| decision | ADR-B10 in [backend-architecture-decisions.md](backend-architecture-decisions.md) |
| firmware fact | **the wearable does not keep history across disconnections** (section 1) |

## 1. What the firmware does while disconnected (audited)

Evidence comes from [ble-communication-protocol.md](ble-communication-protocol.md) section 6 and
`firmware/esp32/auralis_model_d/ble_link.h` (lines 27 and 128).

- The device keeps monitoring: windows are computed and the local alert policy runs without a link.
- **Nothing is buffered while no session is active.** Produced records are only counted and reported in the next
  SESSION_START (`inference_missed`, `events_missed`, `disconnected_ms`). History is never replayed. After a
  reconnect the client receives current state only, plus at most one SNAPSHOT of the latest inference if it is no
  more than 10 s old.
- During a session, unsent inference older than 10 s and unsent status older than 5 s are dropped as stale.
  Events (8 slots) and responses (4) are FIFOs whose overflow is counted.

Therefore **the system does not and cannot promise lossless wearable-to-gateway synchronisation.**
`SyncState.device_history_recoverable` is the constant `false`. Every interval without a session is recorded as
a `disconnected_interval` gap with its device-reported length, and every counted loss as a
`device_reported_missed` gap.

## 2. Five layers, kept distinct

| layer | what it guarantees | what it cannot guarantee | state shown to the user |
|---|---|---|---|
| 1. on-device autonomous operation | monitoring and the local alert run without any link | nothing reaches the gateway while disconnected | the wearable's own indicator |
| 2. BLE transport availability | when connected and compatible: records in order, losses counted | delivery of records produced while disconnected | `connection_state`, `Freshness` |
| 3. gateway durable persistence (planned) | **zero loss of every admitted record after its batch commits**, idempotent re-delivery, gaps stored with records | records lost on the device or in transit; records received but not yet committed when the gateway crashes (≤ 64 records or 250 ms) | `SyncState.gateway_persistence` |
| 4. frontend offline cache | the frontend can show cached history and state while the gateway is unreachable | freshness: cached values are always shown as cached, with their age | client-side "offline" banner |
| 5. recoverable historical sync (gateway → frontend) | the frontend can catch up completely, by cursor, on everything the gateway committed | anything the gateway never committed | sync status, cursor age |

**Zero data loss applies inside the acknowledged durable-storage boundary**: from batch commit in the gateway to
the frontend's acknowledged cursor. Outside that boundary, losses are measured and shown as gaps, never hidden.

## 3. Gateway ingestion (planned)

| concern | rule |
|---|---|
| idempotency and deduplication | every record has `record_key`, scoped by `device_id` (rules: [backend-data-contracts.md](backend-data-contracts.md) section 4.1). A key that exists with identical canonical content is a re-delivery: not stored again, counted |
| conflicts | an equal key with **different** content is stored as well, flagged and reported as an integrity incident; it never overwrites and is never dropped. Identical content is not assumed to mean the same event: keys come from device sequences, the connection or the build time, so identical consecutive observations have different keys. Device records are immutable once committed; only application data (annotations, preferences) changes, and those changes are last-writer-wins guarded by `If-Match` revisions |
| out-of-order records | within a boot, order by device sequence; a record older than the newest committed one is still stored (it fills its place); sequence gaps are closed only by the record itself, never by interpolation |
| duplicates across reconnects | the SNAPSHOT inference at session start has the same key as the original, so it is deduplicated |
| device reboot | a new `boot_id`, or a new boot generation of a reused one, opens a new recording session; the previous one is closed; the interval between them is a gap measured in gateway time |
| gateway restart | on start-up the change log continues from the last committed `change_seq`; connections start from `discovered`; nothing about earlier connections is trusted (ble-session-compatibility.md section 3). The boot history (boot references, generations, sequence floors, latest device time) is restored from storage so that a reused `boot_id` is still recognised; without it a reuse reaches the conflict rule above instead |
| crash recovery | SQLite WAL replay, `quick_check`, then normal operation. Records in flight at the crash are lost and appear as a gap on the next SESSION_START (the device counts them only if they were never sent, so a crash after receipt but before commit is a **gateway-side** gap, detected by the sequence jump) |
| bounded buffering and backpressure | ingestion queue of 1024 records; when full, the link reader stops reading notifications for that link and the BLE stack applies its own flow control. The firmware then counts drops (`dropped_superseded`/`dropped_stale`), which arrive as gaps. No unbounded buffer exists anywhere |

## 4. Gateway → frontend synchronisation (planned API)

- **Feed:** `GET /api/v1/sync/changes?cursor=&limit=` returns `ChangeFeed`: records and gaps in commit order,
  each with `change_seq` (strictly increasing, without gaps per gateway), plus `next_cursor`, `has_more` and
  `cursor_expires_at`.
- **Cursors** are opaque, stable and identity-scoped. A cursor names a position in the change log, not a time.
  Applying a page twice is harmless, because `change_seq` identifies each change and `record_key` with the
  record content identifies each record.
- **Interrupted transfers:** the client advances its stored cursor only after it has durably applied a page.
  Interrupting a transfer loses nothing; the next request repeats from the last applied cursor.
- **Expiry:** when retention or deletion has removed the changes after a cursor, the answer is 410
  `cursor_expired`. The client then rebuilds from snapshots (`/devices/{id}/live`, `/sessions`) and continues
  with the new cursor.
- **Deletion:** a deletion request removes records from the store and the feed. Clients with a cached copy
  receive `resync_required` / `cursor_expired` and must drop the deleted sessions.
- **Status:** `GET /api/v1/sync/status` returns `SyncState` per device: transport state, persistence state, last
  admission, last cursor and `device_history_recoverable: false`.

## 5. Frontend offline cache (contract for the frontend)

- Cache records by `device_id` and `record_key`, and sessions by `session_id`; store the last applied
  `change_cursor`. A change that carries a known key with different content is a conflict the gateway kept: keep
  both, never replace one with the other.
- Every cached value is displayed with its age and as cached. A value is never shown as live unless it came from
  the realtime stream with `Freshness.current`.
- When the gateway is unreachable, show offline status and the time of the last successful sync. Do not show a
  "no stress" state for intervals without data. Gaps are drawn as gaps.
- Cached data falls under the same deletion request: on `cursor_expired` or a deletion notice, the cache drops
  the affected sessions.
- Credentials are never cached (ADR-B11 conditions 8-10): the access credential lives in memory, the refresh
  credential in an HttpOnly cookie or the OS secure store. Cached records are sensitive data stored by the browser
  or app without application-level encryption; the cache keeps only what the views need, and logout or a
  revoked client clears it.

## 6. Batched or compressed transfer

**Not adopted for P4.** One inference window every 5 s is a few hundred bytes. The calculated BLE budget in the
protocol document leaves large headroom, and batching would delay the live view and need a new message type (a
wire change requiring approval). On the gateway → frontend side, `ChangeFeed` already batches up to 500 changes
per page, and HTTP compression can be added without a contract change.

## 7. Proposed later work: device-side buffering (not approved, not planned for P4)

Persistent on-device buffering would make history recoverable. It needs, before any implementation:

| assessment | question |
|---|---|
| flash endurance | write amplification of about 17 000 windows/day on the ESP32-C3's flash; wear levelling; expected life |
| storage | partition size available beside the firmware; hours of history that fit; what is dropped first when full, and how that is counted |
| memory | RAM for a write buffer on a 400 KB SRAM device already shared with BLE |
| battery | energy per flash write and for the catch-up transfer after reconnect |
| security | stored health-adjacent data on a device without flash encryption; erase on unbonding; who may read the history over BLE (Just Works gives no authenticated peer) |
| recovery | power loss during a write; detection of torn or corrupt entries; resuming a transfer; behaviour after a reboot (the history spans boots, so entries need their boot identity) |
| acquisition impact | flash erase and write stall code execution from flash on the ESP32-C3; sampling, the EDA tick schedule and inference timing must be shown unaffected |
| safety | the buffer must never delay the local alert path or the watchdog |
| protocol | a new minor with a history transfer message and acknowledgements, so the device can free entries only after the gateway has committed them (end-to-end acknowledgement) |
| verification | host tests of the buffer logic; on-device timing parity with the existing diagnostic benchmarks; power-loss tests; an endurance projection from measured write counts; physical runs only with separate approval |

Until then the contract keeps `device_history_recoverable: false`, and the UI must say that data from periods when
the wearable was out of range is not available.
