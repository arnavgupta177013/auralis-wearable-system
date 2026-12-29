# AURALIS backend gateway

The local-first gateway between the AURALIS wearable (BLE protocol 1.0 to 1.3) and the application. This release
contains:

- the BLE session compatibility gate: admission, identity, stale-state rejection, reassembly and reconnect policy
- the canonical domain contracts for telemetry, device status, provenance and gaps
- the configuration, lifecycle, observability and health endpoints
- **operational-internal:** the gateway service (device workers over a transport), telemetry ingestion (bounded
  queue, batches, one writer thread), the encrypted store (SQLCipher with keys protected by Windows DPAPI;
  migrations, integrity checks, backups, key rotation, retention, restore) and an internal change-feed reader.
  No endpoint serves them; storage is **off by default**
- **application authentication and authorisation:** local enrolment with a one-time code shown on this console,
  short-lived scoped credentials, refresh rotation and revocation, a deny-by-default operation-permission matrix,
  browser CSRF and cookie protections, rate limits and WebSocket ticket admission; the eight authentication
  operations are served
- **device management and live telemetry:** feature availability, discovery, registration, listing, rename,
  revocation, connection requests, disconnection, device health, capabilities, compatibility and the live snapshot
  (fourteen operations), behind the same authentication; they need the encrypted store
- **USB bench link management (bench only):** the serial port list with each port's last probe, the port selection
  and the last raw sensor lines from the connected bench board (three operations, `/api/v1/bench/usb/...`); outside
  bench mode they report the link as off and list nothing
- **session history and annotations:** the session list and detail with coverage, stored inference windows, device
  status, events and gaps, and user annotations (eight operations), behind the same authentication; they need the
  encrypted store
- **session analytics and trends:** a summary of a session with its coverage, alert episodes and limitations, and hourly
  or daily trends (two operations), behind the same authentication. They need the local user's consent to analytics
- **consent, privacy and retention:** the user's decision for local storage, analytics and export, each on its own; a
  summary of what the gateway holds; how long recordings are kept (five operations). **Nothing is recorded without the
  consent to local storage**, and nothing is deleted unless the user sets a limit
- the versioned application API contract; its synchronisation, export, deletion, preference, notification and
  simulator operations are designed but **not served**

It does not connect to a device: physical BLE discovery, pairing, connection and collection are refused in code in
this release, so the gateway runs over synthetic transports only (tests, demonstration, benchmark), which are
injected through `create_app`; no setting selects one. Under `serve` there is no transport: the device operations
answer, but a scan or a connection request is refused with `409 conflict`. No participant data is stored. Nothing here is clinically validated or a medical device.

| topic | document |
|---|---|
| architecture | [backend-architecture.md](../../documentation/system-architecture/backend-architecture.md) |
| decisions | [backend-architecture-decisions.md](../../documentation/system-architecture/backend-architecture-decisions.md) |
| BLE compatibility | [ble-session-compatibility.md](../../documentation/system-architecture/ble-session-compatibility.md) |
| data contracts | [backend-data-contracts.md](../../documentation/system-architecture/backend-data-contracts.md) |
| REST contract | [application-api-contract.md](../../documentation/system-architecture/application-api-contract.md) |
| real-time contract | [realtime-event-contract.md](../../documentation/system-architecture/realtime-event-contract.md) |
| offline and sync | [offline-synchronization-architecture.md](../../documentation/system-architecture/offline-synchronization-architecture.md) |
| frontend integration | [frontend-api-integration-matrix.md](../../documentation/system-architecture/frontend-api-integration-matrix.md), [frontend-authentication-integration.md](../../documentation/system-architecture/frontend-authentication-integration.md), [frontend-device-integration.md](../../documentation/system-architecture/frontend-device-integration.md), [frontend-session-integration.md](../../documentation/system-architecture/frontend-session-integration.md), [frontend-analytics-integration.md](../../documentation/system-architecture/frontend-analytics-integration.md), [frontend-privacy-consent-integration.md](../../documentation/system-architecture/frontend-privacy-consent-integration.md) |
| security | [backend-security-threat-model.md](../../documentation/system-architecture/backend-security-threat-model.md) |
| verification | [backend-verification-strategy.md](../../documentation/system-architecture/backend-verification-strategy.md), test records: [foundation](../../documentation/system-architecture/test-evidence/backend-foundation-test-record.md), [gateway and persistence](../../documentation/system-architecture/test-evidence/gateway-persistence-test-record.md), [authentication and authorisation](../../documentation/system-architecture/test-evidence/authentication-authorization-test-record.md), [device management and live telemetry](../../documentation/system-architecture/test-evidence/device-management-telemetry-api-test-record.md), [session history and annotations](../../documentation/system-architecture/test-evidence/session-history-annotations-api-test-record.md), [query validation and device reads](../../documentation/system-architecture/test-evidence/api-consistency-device-reader-lifecycle-test-record.md), [session analytics and trends](../../documentation/system-architecture/test-evidence/session-analytics-trends-test-record.md), [consent, privacy and retention](../../documentation/system-architecture/test-evidence/consent-privacy-retention-test-record.md) |

## Environment

You need Python 3.11 (the package requires `>=3.11,<3.12`). Every command below runs in PowerShell from
`software\backend`.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements\development.txt
.\.venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e ..\ble-reference-client -e .
.\.venv\Scripts\python.exe -m pip check
```

- **The locks.** `requirements\development.txt` is the hash-locked development set, which includes pip,
  setuptools and wheel. `requirements\runtime.txt` is the hash-locked runtime subset. Both are generated by
  pip-compile.
- **The local packages.** `auralis-ble-reference-client` is this repository's own decoder. It is installed from the
  checkout, never from an index. Installing it and the backend with `--no-build-isolation` uses the locked setuptools.
- **Changing a dependency.** Edit `requirements\*.in` and `pyproject.toml` together; `tests\test_packaging.py`
  checks that they agree, that both locks pin every direct dependency within its range with hashes, and that the installed environment matches the development lock. Then regenerate the locks with the commands recorded in their headers (the runtime lock from `requirements`, the development lock from `software\backend`):

  ```powershell
  Push-Location requirements
  ..\.venv\Scripts\pip-compile.exe --allow-unsafe --generate-hashes --no-emit-index-url --output-file=runtime.txt --strip-extras runtime.in
  Pop-Location
  .\.venv\Scripts\pip-compile.exe --allow-unsafe --generate-hashes --no-emit-index-url --output-file=requirements/development.txt --strip-extras requirements/development.in
  ```

## Run

```powershell
.\.venv\Scripts\python.exe -m auralis_backend check-config
.\.venv\Scripts\python.exe -m auralis_backend serve
```

- **Address.** The server listens on `127.0.0.1:8765`, and only on loopback: `AURALIS_BACKEND_BIND_HOST` accepts a
  loopback IP literal (`127.0.0.1` or `::1`) and nothing else. No setting exposes the server on a network; that
  waits for the adversarial verification of the authentication and TLS (ADR-B05, ADR-B11).
- **Endpoints.** `GET /health/live`, `GET /health/ready` and the authentication operations
  (`/api/v1/auth/...`, `/api/v1/identity`, `/api/v1/realtime/tickets`). Every other `/api/v1` path needs a bearer
  credential (401 without one) and returns 404 until it is implemented.
- **Enrolment codes.** When a browser page asks to enrol, `serve` prints a one-time code on this console (standard
  output) with the page's origin, its label and the requested scopes. Give the code only to the page you expect;
  anyone who can read this console can enrol. Codes never reach the log. Browser pages can enrol only from origins
  in `AURALIS_BACKEND_CORS_ALLOWED_ORIGINS` (none by default), for example
  `$env:AURALIS_BACKEND_CORS_ALLOWED_ORIGINS = '["http://127.0.0.1:5173"]'`. The client procedure is in the
  [frontend authentication guide](../../documentation/system-architecture/frontend-authentication-integration.md).
- **Stopping.** Ctrl+C (or Ctrl+Break, or SIGTERM) stops the server gracefully. The exit status says what happened,
  and the last log line (`app.exit`) repeats it: 0 stopped cleanly, 1 shutdown incomplete, 2 invalid configuration,
  3 the server never started (for example the port is in use).
- **Garbage collection.** `serve` keeps the objects of its start-up out of full garbage collections, whose pauses would
  otherwise reach the answers; `collector.startup_objects` in the log says `permanent`. It assumes a process of its own.
  An application made with `create_app` in another process leaves the collector alone unless `dedicated_process=True`
  is given ([details](../../documentation/system-architecture/backend-architecture.md)).
- **Settings.** All settings are environment variables prefixed `AURALIS_BACKEND_`; the
  [table](../../documentation/system-architecture/backend-architecture.md) lists them.
- **Refused configurations.** A misspelled or unknown variable is refused by name, and so is any invalid value,
  including every non-loopback bind address (exit status 2).

```powershell
$env:AURALIS_BACKEND_LOG_FORMAT = "text"
.\.venv\Scripts\python.exe -m auralis_backend serve
Remove-Item Env:AURALIS_BACKEND_LOG_FORMAT
```

### Encrypted storage (Windows only)

```powershell
$env:AURALIS_BACKEND_STORAGE_ENABLED = "true"
# optional; default %LOCALAPPDATA%\AURALIS\backend. Must be local, not a link and not inside a source checkout.
$env:AURALIS_BACKEND_STORAGE_DIR = "D:\auralis-store"
.\.venv\Scripts\python.exe -m auralis_backend serve
```

- **Files.** `gateway.db` (+ `-wal`, `-shm`): the SQLCipher-encrypted database. `keys\key-ring.json`: the keys,
  each wrapped by DPAPI for the current Windows user. `backups\`: encrypted backups and their manifests.
  `gateway.lock`: one process at a time. `consent-withdrawals.json` exists only while a withdrawal of consent is not
  in the database yet.
- **Keys.** Generated on first use; never in settings, the environment, arguments, logs or the database. They are
  bound to the Windows user profile: **losing the profile or the key ring makes the data unrecoverable** (there is
  no escrow). On other platforms the store refuses to open.
- **Fail closed.** A missing or wrong key, a damaged key ring or a database failing its integrity checks stops the
  store (`/health/ready` reports `persistence` `not_ready` with the reason; `/health/live` stays 200). Nothing is
  repaired, recreated or opened in clear automatically.

Maintenance commands (run them with the server stopped; output is JSON, failures print a stable code on standard
error and exit 1; invalid configuration exits 2):

```powershell
.\.venv\Scripts\python.exe -m auralis_backend storage-status
.\.venv\Scripts\python.exe -m auralis_backend storage-backup
.\.venv\Scripts\python.exe -m auralis_backend storage-rotate-key --purpose database   # or cursor
.\.venv\Scripts\python.exe -m auralis_backend storage-retention --older-than-days 90
.\.venv\Scripts\python.exe -m auralis_backend storage-restore --backup backup-20261201T120000000000Z-abcdef
```

`storage-retention` deletes whole recording sessions without an open connection, once, whatever limit the user has set
in the application (that one is applied every hour while the server runs, see below); existing backups keep them until they
rotate out. Restore verifies the backup, re-encrypts it with the active key, expires every synchronisation cursor
and keeps the replaced database with its journal files in a directory of its own (`replaced/<time>`; a second
restore in the same instant gets `<time>-2`). Nothing displaced is ever overwritten or deleted. A restore never
restores permission to connect a device: at the next start every registered device that is not revoked needs
reauthorisation (connection requests answer 409 until the device is registered again, which keeps its identifier and
history; the device reads `reauthorisation_required: true` meanwhile), revoked devices stay revoked and every
`Idempotency-Key` record is dropped. It never restores a consent either: every grant has to be given again
(`consents_to_renew` counts them), and the retention limit has to be set again.

- **Interrupted restore.** The restore records its progress in `restore-intent.json` before it moves any file. If it
  is interrupted (crash, power loss), the store refuses to open (`restore_incomplete`) and `storage-status` reports
  `"state": "restore_incomplete"` with the backup and the directory that holds the displaced database. Run the same
  `storage-restore` again: it completes the sequence with the same directory.

- **After a crash or power loss.** The next start checks the database and records the unclean stop. Every connection
  that was open gets a `gateway_interrupted` gap: data received after the last commit may be missing (the count is
  unknown and is not guessed). If the same wearable boot reconnects, any actual loss is measured exactly as a
  sequence gap.
- **Capacity.** `storage_max_database_bytes` counts `gateway.db` with its `-wal`, `-shm` and `-journal` files.
  Backups, the key ring and `replaced/` are not counted. When writes stop, records are counted as
  lost and become a gap once writes resume. Nothing is ever deleted to make room (the scheduled
  retention deletes by age alone, and only with a limit the user has set): free space, or run `storage-retention`. `storage-status` shows the headroom
  (`capacity`: database bytes and limit, free disk space and minimum, backup bytes); readiness gives no early warning before the limit.
- **Incomplete backups.** A backup interrupted by a crash or a full disk leaves files that are never listed or
  restored. The next backup removes `*.partial` files. `storage-status` lists any other leftovers in
  `incomplete_backups`; remove them by hand with the server stopped.

### Application clients

With storage enabled, enrolled clients and their refresh credentials (as digests only) are kept in the encrypted
store, and `auth-anchor.json` beside it records the credential revision. `storage-restore` ends every client of the
restored copy (its output reports `credential_clients_revoked`; telemetry is kept), and an older database put in
place by other means is detected by the anchor at the next start and revokes every client, so revoked clients never
return. With storage disabled, credentials live in memory and a restart ends every session. If the store cannot be
opened, authentication is unavailable (503); there is no fallback.

The `authentication` entry of `/health/ready` is not ready with `state` `revocation_pending` while an
administrative revocation is in force but not yet recorded by the store (it is retried with every credential
operation, and a restart in the meantime revokes every client; if `auth-anchor.json` cannot be written either, the
detail says that a restart would undo it), and ready with `anchor_stale` while `auth-anchor.json`
could not be written (retried likewise; `auth-status` shows `anchor_behind`). A browser session ends after 8 192
renewals (`max_refresh_generations`) and enrols again. Logout is accepted only from the origin the client enrolled
from. A living session keeps the digest of every refresh credential it was issued (reuse detection); an ended one
keeps only its last digest, and ended clients are deleted 7 days after they ended. With the default limits the
credential tables hold at most about 161 000 digests (about 41 MiB written densely).

```powershell
.\.venv\Scripts\python.exe -m auralis_backend auth-status               # clients (no credentials) and the next start's check
.\.venv\Scripts\python.exe -m auralis_backend auth-reset --confirm      # revoke every client
```

Run them with the server stopped. `auth-status` exits 1 and prints `credential_state_invalid` if a stored client
row fails validation; authentication then stays unavailable until `auth-reset --confirm`.

### Devices and live telemetry

The device operations (`/api/v1/features`, `/api/v1/discovery`, `/api/v1/devices/...`) keep registrations, display
names, revocations and idempotency records in the encrypted store (migration `0003_device_management`, applied with
a backup at the first start). Without storage, feature availability, discovery and scans still answer, the
registry operations answer 503 `storage_disabled`, and `/api/v1/features` says which features need the store. At most 64 devices can be registered. Revocation needs the `admin` scope. A revoked device stays
revoked across restarts, and no device reconnects on its own after a restart. Registration and revocation take an
`Idempotency-Key` header (16-64 characters of `[A-Za-z0-9_-]`, kept 24 hours as a digest; a replay answers the first
status with the device's current representation). Live values are `current` only while the gateway holds a link to
the same device boot and the value is recent, measured from the instant the transport delivered it; otherwise they
are `stale` or `unavailable`, never invented. The client procedure is
[frontend-device-integration.md](../../documentation/system-architecture/frontend-device-integration.md).

### Session history and annotations

The session operations (`/api/v1/sessions/...`) read what the gateway stored; nothing is recomputed or filled in. They
need the encrypted store (migration `0004_session_history`, applied with a backup at the first start) and answer 503
without it. A session is one device boot. Lists page with cursors (24 hours); without `origin` only live-device sessions
are listed. Annotations take an `Idempotency-Key` like registrations, are stored exactly as sent, cannot be changed or
deleted singly and are deleted with their session (retention). A new one needs the consent to local storage. A session takes at most 1 000 annotations, and all
annotations together 64 MiB of charged storage; both refuse with 409. Annotations also stop 1/32 of
`storage_max_database_bytes` before telemetry does. A development database created with an earlier, unreleased form of
migration `0004` has no annotation account: adding an annotation answers 503 there, and the database must be created again.
The client procedure is [frontend-session-integration.md](../../documentation/system-architecture/frontend-session-integration.md).

### Session analytics and trends

`GET /api/v1/sessions/{session_id}/analytics` and `GET /api/v1/analytics/trends` count what the device decided and the
gateway stored; no answer is stored. Trends count live-device records unless `origin` names another origin. A session
with more than 20 000 alert episodes has no summary (409), and one summary is computed at a time. Migration
`0005_session_analytics` adds the number of windows in each hour of a session, kept by a trigger, and two indexes. It is
applied with a backup at the first start, which takes longer the more history there is (measured for 30 days in the test
record). Both operations need the encrypted store and the local user's consent to analytics; without it they answer 403
`consent_required`, and `/health/ready` says so (`session_analytics`, `consent_required`) and stays ready. The client
procedure is
[frontend-analytics-integration.md](../../documentation/system-architecture/frontend-analytics-integration.md).

### Consent, privacy and retention

`/api/v1/consents` and `/api/v1/privacy` keep the user's decisions in the encrypted store (migration
`0006_consent_privacy`, applied with a backup at the first start). An upgraded store starts without any consent: until the
user gives the consent to local storage, no device is connected and no annotation is stored; the existing history stays
readable. No setting, environment variable or argument supplies a consent.

- **Notices.** The text and version for each purpose are in `contracts\catalogue\consent-notices.json`, generated from
  `domain/notices.py`. A changed text needs a new version (a test pins them), and a new version ends earlier grants. The
  texts are drafts until the project owner approves them.
- **Withdrawal** closes the connections and stops recording at once; stored recordings stay. If it cannot be stored,
  nothing is processed all the same while the server runs, and it is retried every minute and at the stop.
  `/health/ready` reports `privacy_management` with `withdrawal_pending` if `consent-withdrawals.json` in the storage
  directory keeps it across a restart, or with `withdrawal_unprotected` if that could not be written either (free disk
  space before the server is stopped: a restart would undo the withdrawal). Do not delete or edit that file; the server
  removes it. If it is not exactly what the server wrote, every consent ends at the next start and has to be given again; if
  it cannot be read, the store does not open (`withdrawals_unavailable`): close the program that uses it and start again. A
  `503` does not say whether a decision is in force: read `list_consents`, and never repeat a decision automatically.
- **Retention.** Default: keep everything. With a limit, an hourly job deletes whole sessions whose last record is older,
  in small steps, and logs `retention.applied` with counts only. The database file does not shrink; to compact it, run
  `storage-retention` with the same number of days with the server stopped. `logs_days` is stored without effect:
  this backend writes to standard error, and whoever starts it decides how long that is kept.

The client procedure is
[frontend-privacy-consent-integration.md](../../documentation/system-architecture/frontend-privacy-consent-integration.md).

### Synthetic demonstration and benchmark

All of them use synthetic wearables only and a fresh temporary store (DPAPI with a tool-specific entropy); every output
is labelled synthetic. None touches a radio or a device, and their numbers say nothing about radio,
connection-interval or power behaviour.

```powershell
.\.venv\Scripts\python.exe tools\synthetic_pipeline_demo.py            # nine end-to-end scenarios, JSON report
.\.venv\Scripts\python.exe tools\ingestion_benchmark.py --realtime-minutes 10 --out bench.json
.\.venv\Scripts\python.exe tools\auth_benchmark.py --out auth-bench.json  # authentication performance, about 40 min
.\.venv\Scripts\python.exe tools\device_api_demo.py                   # device workflow on a loopback server, JSON report
.\.venv\Scripts\python.exe tools\device_api_benchmark.py --out device-bench.json  # device API performance
.\.venv\Scripts\python.exe tools\session_api_demo.py                  # session history workflow on a loopback server
.\.venv\Scripts\python.exe tools\session_api_benchmark.py --out session-bench.json  # session API performance
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --data DIR  # 30 days of synthetic history, about an hour
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --data DIR --out workload.json  # paced request mix, about 45 min
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --one-boot --data DIR2  # the same as one session
.\.venv\Scripts\python.exe tools\session_analytics_demo.py                # analytics workflow with the consent of a synthetic user
.\.venv\Scripts\python.exe tools\privacy_api_demo.py                      # consent, privacy and retention workflow
.\.venv\Scripts\python.exe tools\privacy_api_benchmark.py --daily DIR --out privacy-bench.json  # needs the 30 daily sessions
.\.venv\Scripts\python.exe tools\session_analytics_benchmark.py --daily DIR --one-boot DIR2 --out analytics-bench.json
.\.venv\Scripts\python.exe tools\summary_interference_benchmark.py --prepare --one-boot DIR2 --data DIR3  # adds fragmented sessions
.\.venv\Scripts\python.exe tools\summary_interference_benchmark.py --data DIR3 --out interference.json  # long summaries beside everything else
```

Keep benchmark reports out of the repository.

### Optional BLE adapter dependency

`bleak` is not part of the runtime lock: the adapter imports it only when a physical transport is used, and
physical collection is refused in code (`PHYSICAL_COLLECTION_AUTHORISED = False`). For the later physical
verification it installs reproducibly, hash-locked, on top of the runtime lock (`requirements\ble.txt`, compiled
from `requirements\ble.in` against `runtime.txt`; Windows wheels):

```powershell
$ble = "$env:TEMP\auralis-ble"            # its own environment, not the development one
py -3.11 -m venv $ble
& "$ble\Scripts\python.exe" -m pip install --require-hashes -r requirements\runtime.txt -r requirements\ble.txt
& "$ble\Scripts\python.exe" -m pip check
```

Installing it enables nothing: the gateway still refuses a physical transport.

### USB bench link (bench only)

**Bench only: diagnostic bench firmware, test fixtures, never a person.** With `AURALIS_BACKEND_BENCH_USB_SERIAL=true`,
`serve` starts the gateway with the USB serial bench transport (`gateway/usb_serial_bench.py`). It reads a wearable
that runs the diagnostic firmware's USB bench link (`firmware_build.py --mode diagnostic --ble --serial-link`). The
bytes on the cable are the BLE protocol's own messages, so the gate, compatibility check, validation, storage and API
are those of the BLE path. The gateway admits this one transport only with the setting, and the transport admits only
DEVICE_INFO with the diagnostic-build flag. Physical BLE stays refused. It needs the encrypted store and `pyserial`,
hash-locked on top of the environment (`requirements\bench.txt`):

```powershell
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements\bench.txt
$env:AURALIS_BACKEND_STORAGE_ENABLED = "true"
$env:AURALIS_BACKEND_BENCH_USB_SERIAL = "true"
# $env:AURALIS_BACKEND_BENCH_USB_SERIAL_PORT = "COM5"   # only to pick one of several Espressif boards
.\.venv\Scripts\python.exe -m auralis_backend serve
```

On Windows, `scripts\windows\Start-Auralis.ps1 -Mode Bench` (from the repository root) sets these settings, and the website's CORS origin, for
the gateway's own window, starts the website beside it and waits for both; `Setup-Auralis.ps1` makes the environment
including `bench.txt`, and `Check-Auralis.ps1 -Ports` lists the serial ports.

The transport opens only Espressif USB ports (vendor 0x303A, or the one configured or selected port). It offers a
port as a candidate only after a valid DEVICE_INFO came back on it, and it never toggles DTR/RTS (that resets the
ESP32-C3). The website's Device Manager uses three bench operations: `GET /api/v1/bench/usb/ports` (`read`; every
serial port with its last probe outcome `auralis`, `busy` or `not_auralis`, and which one is selected or held),
`PUT /api/v1/bench/usb/port` (`write`; one port, or `null` for every Espressif port; 409 `bench_mode_off` for a named
port outside bench mode, 404 for an unknown one) and `GET /api/v1/bench/usb/raw` (`read`; the last 120 `AURL R` raw
lines of the connected board, kept in memory only: never stored, never passed to the gate or the model).
`POST /api/v1/devices/{device_id}/disconnection` (`write`) ends a connection without revoking the device. It reports a lost link
when the port fails, when the device restarts or when the device stays silent. The whole procedure, with the firmware
build, flashing and the physical acceptance steps, is in
[usb-bench-link.md](../../documentation/setup-guides/usb-bench-link.md).

For developing the dashboard without a wearable, `tools\frontend_dev_gateway.py` serves the real application with a
scripted synthetic wearable and prints the enrolment codes. On POSIX it can also run the USB bench transport against
an emulated bench link on a pseudo-terminal (`--usb-bench-emulator`). Its records are labelled simulated or
device_synthetic, never device data.

### Runtime-only environment

The development environment above contains test and analysis tools. To run the server with the runtime lock only,
build the two local packages as wheels with the development environment, then install them and the runtime lock
into an environment that has no pip of its own:

```powershell
$rt = "$env:TEMP\auralis-runtime"; $dist = "$env:TEMP\auralis-dist"
.\.venv\Scripts\python.exe -m pip wheel --no-deps --no-build-isolation -w $dist ..\ble-reference-client .
py -3.11 -m venv --without-pip $rt
.\.venv\Scripts\python.exe -m pip --python "$rt\Scripts\python.exe" install --require-hashes --no-deps -r requirements\runtime.txt
.\.venv\Scripts\python.exe -m pip --python "$rt\Scripts\python.exe" install --no-deps (Get-ChildItem "$dist\*.whl").FullName
.\.venv\Scripts\python.exe -m pip --python "$rt\Scripts\python.exe" check
& "$rt\Scripts\python.exe" -m auralis_backend check-config
& "$rt\Scripts\python.exe" -m auralis_backend serve
```

The result holds exactly the 21 runtime pins and the two local packages: no pip, setuptools, test or analysis tool.
`check-config`, `serve`, the health endpoints and the storage commands work there. `export-contracts` needs a repository checkout and
says so (exit status 1).

## Contracts

The files in `contracts\` are generated:

- `openapi\implemented-v1.json` (served)
- `openapi\planned-v1.json` (designed, not served)
- `asyncapi\realtime-v1.json`
- `schemas\*.schema.json`
- `catalogue\*.json`
- `examples\`

```powershell
.\.venv\Scripts\python.exe -m auralis_backend export-contracts           # regenerate
.\.venv\Scripts\python.exe -m auralis_backend export-contracts --check   # fail if the committed files differ
```

## Verify

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check src tests tools
.\.venv\Scripts\python.exe -m ruff format --check src tests tools
.\.venv\Scripts\python.exe -m mypy src tools
.\.venv\Scripts\python.exe -m bandit -q -c pyproject.toml -r src tools
.\.venv\Scripts\python.exe -m pip_audit --require-hashes --disable-pip --no-deps -r requirements\runtime.txt
.\.venv\Scripts\python.exe -m pip_audit --require-hashes --disable-pip --no-deps -r requirements\development.txt
.\.venv\Scripts\python.exe -m pip_audit --require-hashes --disable-pip --no-deps -r requirements\ble.txt
.\.venv\Scripts\python.exe -m coverage erase
.\.venv\Scripts\python.exe -m coverage run -m pytest
.\.venv\Scripts\python.exe -m coverage combine
.\.venv\Scripts\python.exe -m coverage report
.\.venv\Scripts\python.exe tools\mutation_check.py
```

- **Mutation check.** `tools\mutation_check.py` applies each mutant to a temporary copy of `src` and runs the
  targeted tests; every mutant must be killed by a test failure (a mutant that does not compile, stops pytest before
  the tests run, or exceeds the time limit fails the check). It never changes the working tree, and it checks this by
  hashing the backend tree and its `git status` before and after. `--jobs 6` runs mutants in parallel, each with a temporary
  directory of its own; `--control` runs every targeted selection on the unmutated source, which must pass; `--json FILE`
  writes the result of every mutant.
- **Coverage.** The `serve` tests start the real server process; coverage measures those processes too and writes
  one data file per process, which `coverage combine` merges before the report.
- **Network access.** pip-audit queries a public vulnerability database. It is the only verification step that
  needs the network.

## Query parameters and cancelled requests

Every `/api/v1` operation refuses a query parameter it does not declare, and one given twice, with 422 before it does
anything. The declared names are read from the route; a route without the check (`KnownParameters`, last of its
dependencies) does not start. A cancelled request ends at once, but a database read that has begun runs to its end: the
device and session services account for it, and a shutdown that could not wait for it names it (`device_reads`,
`session_reads`) and exits with 1.

## Safety boundaries

The backend sends no command to the device and has no actuator, acquisition or firmware-update path. On the USB bench link it sends only the link's own control lines (identity request, open, subscribe,
unsubscribe, close), the counterparts of a BLE connection, INFO read and subscription; the firmware has no line for a
COMMAND write. The raw `AURL R` lines it receives are bench diagnostics: parsed with fixed bounds, held in memory,
served only to an authenticated `read` client in bench mode, and never stored or scored.
Its outputs describe physiological patterns from the device. They are not diagnoses and are not medical advice.
