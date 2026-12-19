# Backend security and privacy threat model

| item | value |
|---|---|
| scope | the local backend (`software/backend/`), its BLE link to the P4 wearable as seen by the gateway, the planned API, storage and frontend interface |
| out of scope | firmware internals (covered by [ble-communication-protocol.md](ble-communication-protocol.md) section 4), the operating system, physical attacks on the wearable |
| status | controls marked **implemented** are in the code and tested (foundation; gateway, ingestion and encrypted storage of 18 Dec 2026, operational-internal); **planned** controls are design for the named milestone |
| data classification | physiological records, model outputs, device identity tied to a person and annotations are **sensitive personal data** (health-adjacent). Operational logs must contain none of them |

## 1. System and trust boundaries

```mermaid
flowchart LR
    W["Wearable (P4)"] -- "BLE, LESC Just Works, bonded, encrypted\n(no MITM protection)" --> G
    subgraph host["User's computer (trust: the OS account)"]
        G["Gateway / backend\nloopback :8765"]
        DB[("SQLCipher store\n+ DPAPI key ring")]
        G --- DB
        B["Browser / app\n(frontend)"]
        O["Other local processes"]
    end
    B -- "HTTP + WebSocket on loopback\n(token planned)" --> G
    O -. "can reach loopback" .-> G
    WEB["Web pages in the browser"] -. "DNS rebinding / CSRF attempts" .-> G
    LAN["Phone on the LAN"] -. "refused in this release\n(security milestone first)" .-> G
```

Trust boundaries:
1. **radio**: the BLE link;
2. **loopback**: every local process and every web page loaded in a local browser can attempt requests;
3. **disk**: the encrypted database, its WAL, the key ring, backups and (planned) exports;
4. **network**: none in this release. A non-loopback bind is refused in code (ADR-B05) until the security
   milestone has implemented and adversarially verified ADR-B11.

## 2. Threats and controls

| id | threat | impact | implemented controls | planned controls | residual risk |
|---|---|---|---|---|---|
| T-BLE-1 | **device impersonation**: another peripheral advertises the AURALIS service and declares a valid identity | false records admitted as the user's | GATT profile check; fail-closed assessment; identity must match the frozen model and a known hardware pair; same-boot identity conflicts refused; records must agree with the assessment | bonded-peer binding: a registered `device_id` accepts only its bonded address; revocation | **high on its own merits**: the declaration is not authenticated, so a careful impostor that copies a real DEVICE_INFO is indistinguishable. Mitigated by bonding and registration (planned) |
| T-BLE-2 | **unauthorised pairing / MITM**: an attacker pairs during the bonding window or intercepts pairing | eavesdropping, injection | firmware: pairing window, LESC only, encryption required for DATA (protocol doc section 4); gateway: COMM_DIAG reporting an unencrypted link faults the connection; `security_level_not_verifiable` grants nothing | user guidance: pair only in private, close to the device | **Just Works gives no authenticated MITM protection**; an active attacker within range during pairing can interpose. Encryption protects only against passive eavesdropping after a clean pairing |
| T-BLE-3 | **malformed records**: crafted fragments, lengths, CRC collisions, unknown types | crash, memory growth, wrong values | reference client framing and CRC; bounded reassembly (320 B, 20 fragments, 2 s); unknown types refused; domain validation; per-connection error budgets, then `faulted`; pre-admission buffer of 16 | fuzz the gateway with the firmware's fuzz corpus (security milestone) | low |
| T-BLE-4 | **replay and duplicate records** | duplicated or stale data | transport sequence gap detection; record keys bound to boot, boot generation and (where needed) connection; a re-sent snapshot keeps its key; identical consecutive observations keep separate keys implemented (18 Dec 2026): the store applies these rules: equal key and canonical content = re-delivery (counted), equal key with different content = conflict, kept and flagged, never dropped (backend-data-contracts.md section 4.1); ingestion batches are idempotent by `batch_id` | an attacker who can inject after T-BLE-2 can replay within a boot; detected only as a conflict if the content differs |
| T-BLE-5 | **device and session identity spoofing** across reconnects | records attributed to the wrong boot or device | fresh state per connection; boot transitions classified; identity conflicts refused; status hardware must match the assessment; a reused `boot_id` (first session again, sequences or device time going back) starts a new boot generation | boot history persisted and restored across gateway restarts (implemented 18 Dec 2026); registration binding (T-BLE-1, planned) | as T-BLE-1. A compatible peer is not an authenticated device (ADR-B11) |
| T-API-1 | **unauthorised telemetry access** by a local process or web page | disclosure of sensitive data | no data endpoint is served; loopback-only bind enforced twice in code (no exposure setting exists); Host allow-list (DNS rebinding); CORS only for exact origins; `no-store` | ADR-B11 conditions 1-20: short-lived scoped credentials on every `/api/v1` operation, also on loopback; WebSocket tickets | until the security milestone, the API must not be implemented without authentication (rule for the API milestone) |
| T-API-2 | **broken object-level authorisation** (another device's or session's records by id) | disclosure | opaque, non-sequential identifiers | every repository query filters by the identity's accessible devices; tests per operation | one local identity in P4 limits the impact |
| T-API-3 | **injection** (SQL, path, log, header) | data corruption, disclosure | all input validated by Pydantic models (`extra="forbid"`, patterns on ids and cursors); request ids accepted only if harmless; route templates logged, not raw paths | SQLAlchemy bound parameters only (no string SQL); export file names generated, never from input | low |
| T-API-4 | **WebSocket subscription abuse** | resource exhaustion, disclosure | contract limits (4 connections, 8 devices, 256-message queue, 4 KiB messages, idle timeout) | ticket auth, Origin check, per-identity device access, close codes | low after implementation |
| T-API-5 | **cross-origin requests** (CSRF from a web page) | unwanted state changes | CORS exact origins only, none by default; Host check | access credentials sent as bearer headers, which browsers never attach on their own; the refresh cookie is HttpOnly, `SameSite=Strict`, path-restricted, and its requests need an exact `Origin` and a custom header (ADR-B11 conditions 10-11); `Origin` check on the WebSocket | low |
| T-RES-1 | **resource exhaustion** (large bodies, slow clients, device floods) | denial of service | 64 KiB body limit including chunked; bounded gate buffers and budgets; task limit 32; shutdown timeout implemented (18 Dec 2026): bounded per-connection notification queue (overflow → deliberate disconnect and a loss gap), bounded ingestion queue with backpressure, bounded carry-over (three attribution levels with exact counts, one frozen recovery batch; corrected 19 Dec 2026), bounded cross-thread callback hand-off (at most one scheduled loop callback per worker, also with notifications delivered from both threads), a shutdown that returns within its deadline with any queue state, database size and free-space limits; planned: rate limits per identity, WebSocket slow-consumer closing | local process can still consume CPU; acceptable for a local service |
| T-LOG-1 | **sensitive information in logs** | disclosure through a less protected channel | redaction of secret, identifier and physiological field names; no bodies, query strings or raw paths; exceptions without messages or paths | file sink with rotation and retention | redaction is name-based; mitigated by logging only named events |
| T-SEC-1 | **secrets exposure** | token forgery or reuse; database decryption | storage keys (18 Dec 2026) are generated with `secrets`, held only in the DPAPI-protected key ring and in process memory, applied with `PRAGMA key` on the driver connection (never through SQLAlchemy, whose errors quote statements), never in configuration, environment, arguments, logs, exceptions or the database (`test_security_end_to_end.py`, `test_persistence_engine.py`, `test_security_keys.py`); no hardcoded credential; the repository `.gitignore` excludes `.env`, `.env.*`, `secrets/` and `*.key`; the backend `.gitignore` excludes databases, exports and logs | opaque credentials stored only as hashes in user-only storage; never in the environment dump, logs, errors or URLs; rotation and revocation (ADR-B11 conditions 1-3, 8, 14) | - |
| T-DEP-1 | **dependency vulnerabilities and supply chain** | code execution | hash-locked requirements installed with `--require-hashes`; pip-audit (no known vulnerabilities, 2026-12-12); bandit clean | pip-audit in each milestone's verification; scheduled re-lock | new advisories after the lock date |
| T-DATA-1 | **local database theft** (stolen laptop, copied files, backup copies, other OS users) | disclosure of history | implemented (18 Dec 2026): SQLCipher 4 page encryption of the database and its WAL with a 256-bit key; temporary storage in memory; backups encrypted; keys wrapped by DPAPI for the current Windows user; canary tests with positive controls find no plaintext in the database, WAL, shared-memory file or backups (section 3.1); development uses synthetic data only | user-only file permissions on non-Windows platforms; `PrivacySummary.encryption_at_rest` reporting when served | **DPAPI binds the key to the Windows user, not to a separate secret**: any process running as that user (including malware) can unwrap the key, and an unlocked session is not protected. The key is in process memory while the store is open (SQLCipher's memory security reduces, but does not remove, exposure through swap or hibernation). OS disk encryption remains recommended |
| T-DATA-2 | **unauthorised exports** | bulk disclosure | none yet | `export` scope; consent purpose `export`; one job at a time; result expires after 24 h; manifest with SHA-256; exports listed in the privacy summary | an exported file is outside the system's control once downloaded |
| T-DATA-3 | **synthetic or simulated data contaminating physical records** | invalid scientific conclusions | origin decided by flags and transport; simulator records must be SYNTHETIC; synthetic device data refused by default; origin on every record; examples labelled `simulated`; the store refuses a record whose origin its transport does not allow or that differs from its session's origin (counted, never promoted); feed scopes name their origins (18 Dec 2026) | origin-filtered queries and exports; simulator database file separate | low |
| T-STO-1 | **key loss, wrong key or corrupted key ring** | data unreadable; risk of silent re-creation | fail closed: a missing ring beside a database, an unreadable or tampered ring, a key bound to another purpose or key id, an unavailable protector, or a key that does not decrypt the file stops the store with a stable code (`recovery_required` or `unavailable`); no plaintext fallback; an existing database is never recreated, and a missing database with backups present is `database_missing` | key-ring backup guidance for the user | **a lost Windows profile or key ring makes the data unrecoverable** (intended: there is no escrow) |
| T-STO-2 | **database tampering or corruption** (modified pages, truncated files) | false history, crash | SQLCipher authenticates every page (HMAC-SHA512); `cipher_integrity_check`, `quick_check` and `foreign_key_check` at open; failure → `recovery_required`, never repaired automatically | - | an attacker with the key (T-DATA-1 residual) can write consistent pages |
| T-STO-3 | **backup substitution, restore path traversal or rollback** | false history; files outside the store read or replaced | restore is offline, accepts only names the store writes (pattern checked before any path is built), verifies the manifest digest, the key binding and integrity, keeps the replaced database, and expires every cursor (new epoch); backups and manifests hold no physiological values in clear | - | a user (or process as that user) can deliberately restore an older valid backup; it is recorded in the storage events, and connections open in that backup get a `gateway_interrupted` gap. A restore is a recorded sequence (`restore-intent.json`): each displaced database moves with its journal files into its own exclusively created `replaced/<time>` directory (never overwritten, even for restores in the same instant), the store refuses to open while a restore is incomplete (`restore_incomplete`), and repeating it completes the same sequence, so an old write-ahead log is never paired with the restored database (corrected 19 Dec 2026) |
| T-STO-4 | **unsafe storage location** (link or junction redirect, network share, inside a source checkout) | data written where it is shared or committed | the directory must be absolute and local, no component may be a link or junction, and it may not lie inside a version-controlled working tree; checked before anything is created; files are checked again before use | - | low |
| T-STO-5 | **concurrent writers or a second instance** | corruption, lost writes | exclusive lock file; one writer thread; maintenance commands refused while the store is open | - | low |
| T-STO-6 | **storage exhaustion** (database limit, full disk during ingestion, backup or migration, WAL growth) | denial of service, loss, torn files | database size (database with its WAL and journal files) and free-space limits stop writes with stable codes (`database_size_limit`, `disk_space_low`); a write that fails on a full disk is rolled back as a whole; losses counted and recorded as `gateway_ingestion_loss` gaps when writes resume; a backup needs free space for a full copy, is written as `*.partial` and renamed only after verification, its partials are removed later and never listed or restored (`incomplete_backups` reports the rest); a migration whose backup fails is not applied; the WAL is truncated to 16 MiB after checkpoints; retention command (no automatic deletion) | scheduled retention | records arriving while writes are refused are lost (counted); backups, the key ring and set-aside databases are outside the size limit (bounded by count, cleared by hand) |
| T-INT-1 | **crash between commit and acknowledgement**; duplicate commit on retry | lost or doubled records; consumers seeing uncommitted data | a batch is one transaction with its `batch_id` marker; a retry finds the marker and changes nothing; nothing is acknowledged or published before commit; crash injection with a killed writer process ; every connection open at an unclean stop (or found open at a clean one) gets a durable `gateway_interrupted` gap (possible loss, count null); a reconnection of the same boot measures the actual loss as an exact sequence gap; crash injection at 7 points inside the write path and with records waiting in the queue | - | Records received but not yet committed when the gateway process dies are lost (the device does not buffer). Their count is known only if the same boot reconnects; after a device reboot, without reconnection, and for records without sequence numbers, the loss stays "possible, count unknown" (recorded, never hidden or invented) |
| T-SYNC-1 | **cursor forgery, replay across scopes, or use after deletion or restore** | disclosure across origins or devices; stale state | opaque cursors with HMAC-SHA256 (cursor key from the key ring), bound to scope, epoch, expiry and feed floor; refusals logged with the code only; no endpoint yet | the endpoint's authentication (ADR-B11) | low |
| T-GW-1 | **callback flooding, stale callbacks, cross-connection or cross-device contamination** | memory growth, records attributed to the wrong connection | transport callbacks only append to a bounded per-connection queue; each connection has an epoch token and older callbacks are dropped and counted; one worker and one `DeviceLink` per device; gate state discarded at every disconnect | - | low |
| T-GW-2 | **unintended physical collection** | recording a person without the approvals this release lacks | `PHYSICAL_COLLECTION_AUTHORISED = False` is a code constant (no setting enables it); the gateway refuses a physical transport; discovery never connects; readiness reports `ble_transport` disabled | physical verification milestone | none in this release |
| T-CMD-1 | **unsafe remote device commands** | physical harm (actuator), invalid data (calibration) | no API operation can command the device (`tests/test_contracts.py`); state-command capabilities never used; Just Works devices declaring state commands rejected | the gateway's command path will only send read-only `cmd_query` | none from the backend; the motor safety blocker remains a hardware matter |

## 3. Control design

| control | design |
|---|---|
| authentication | P4: locally provisioned, short-lived, scoped bearer credentials (ADR-B11, accepted with conditions 1-20; implementation in the security milestone). Credentials are opaque random values (≥ 256 bits) stored only as hashes. A client enrols with a one-time code shown on the gateway console or tray, then holds a short-lived access credential (15 min) in memory and a rotating refresh credential (HttpOnly cookie for the browser, OS secure store for a native client). No external identity provider. This is **application** authentication; it says nothing about the wearable's identity |
| OAuth 2.0 / OIDC with PKCE | **evaluated, deferred.** Appropriate when a public client (browser or native app) obtains tokens from an authorisation server through a redirect. For that case, current best practice requires PKCE for public clients and allows loopback redirects for native apps (RFC 9700, RFC 8252, RFC 7636). The P4 local service has one user and no third-party clients, so an authorisation server adds attack surface without benefit. Migration: the scopes and bearer scheme map directly onto OAuth 2.0 scopes; a local authorisation server or an external OIDC provider can be added without changing the API |
| authorisation | scopes `read`, `write`, `export`, `admin` per operation (`x-required-scope`); object-level checks in repositories; least privilege for second clients |
| session isolation | WebSocket connections carry only subscribed, accessible devices; no broadcast; simulator devices separate |
| device revocation | `revoke_device`: the gateway refuses the device's connections; the user removes the bond on both sides; records remain until deleted |
| token handling | never in URLs (single-use 30 s tickets for the WebSocket), never in logs, errors or diagnostics; access credential in memory, refresh credential in an HttpOnly cookie or OS secure storage, never `localStorage`/`sessionStorage`; constant-time comparison of hashes; expiry, rotation with reuse detection, revocation |
| input validation | implemented: Pydantic everywhere, unknown fields refused, patterns on identifiers, NaN/Infinity refused |
| rate limiting | planned: per-identity token buckets (application-api-contract.md section 2) |
| size limits | implemented: 64 KiB HTTP bodies; WebSocket 4 KiB client messages (contract) |
| secure configuration | implemented: safe defaults, unknown variables refused, unsafe combinations refused at start-up |
| CORS | implemented: exact origins only, no wildcard, no credentials-by-cookie |
| WebSocket origin and authorisation | planned: ticket + `Origin` check before the upgrade |
| secure errors | implemented: uniform envelope with stable code; no stack traces or messages to clients; correlation id for support |
| logging redaction | implemented (backend-architecture.md section 5.1) |
| dependency integrity | implemented: hashes; pip-audit; bandit |
| encryption in transit | loopback only in this release (enforced); TLS is mandatory for any network exposure, which a later release may introduce only with ADR-B11 implemented and verified |
| encryption at rest | implemented (18 Dec 2026): SQLCipher 4 with DPAPI-protected keys (section 3.1, ADR-B07 amendment). Verified on Windows only |
| backup and deletion | implemented: encrypted, verified backups in the storage directory, 3 kept (setting); deletion and retention in one transaction with tombstones, then `VACUUM`; older backups keep data until they rotate out (stated in the command output and documentation) |
| key rotation | implemented: database key by `PRAGMA rekey` (crash-safe: pending key written first, interruption resolved at open); cursor key replacement expires every cursor |

### 3.1 Encryption at rest

**Decision (18 Dec 2026, ADR-B07 amendment):** SQLCipher 4 (4.20, `sqlcipher3` 0.6.5 wheel) with raw 256-bit keys
held in a key ring whose entries are wrapped by Windows DPAPI for the current user. No custom cryptography. The
original assessment follows, with what was verified. **SQLite WAL mode is a journaling mode, not encryption**; here
the WAL holds SQLCipher-encrypted pages. Development and verification still use synthetic data only.

| what must be protected | outcome (verified on Windows 11, Python 3.11) |
|---|---|
| database file | encrypted; canary absent (`test_persistence_engine.py`, `test_persistence_store.py`), positive control with plain SQLite finds it |
| WAL and shared-memory files | WAL pages encrypted; canary absent from `-wal` and `-shm` while the WAL holds the data (same test) |
| temporary files | `temp_store=MEMORY` and the driver's `SQLITE_TEMP_STORE=2` build: no temporary file is written |
| backups | `sqlcipher_export` copies encrypted with the active key; canary absent; verified before use |
| exports | not implemented (planned); they will need their own protection (T-DATA-2) |
| keys and credentials | DPAPI-wrapped key ring beside the database (a DPAPI blob is useless without the user's Windows credentials); key purpose and key id are bound inside the protected plaintext; the ring is refused if tampered |

| what must be protected | notes for the decision |
|---|---|
| database file | the store of record (ADR-B07) |
| WAL and shared-memory files (`-wal`, `-shm`) | the WAL holds recently written pages in full until a checkpoint; the shared-memory file holds the WAL index |
| temporary files | SQLite may write temporary tables, sort and vacuum files; `temp_store=MEMORY` reduces but does not remove this |
| backups | three rotated copies (section 3, "backup and deletion"); each needs the same protection as the database |
| exports | NDJSON/CSV files written for the user; once downloaded they leave the system's control (T-DATA-2) |
| keys and credentials | the database key (if any) and the ADR-B11 credential hashes; a key stored next to the data protects nothing |

| option | covers | key handling | open questions to verify, not assume |
|---|---|---|---|
| OS full-disk encryption (BitLocker / Device Encryption, FileVault, LUKS) | every file on the volume, including WAL, temporary files, backups and exports on that volume | the OS | availability differs by edition (Windows Home offers Device Encryption only on supported hardware); the backend can detect and report it but not enforce it; no protection against other users of the same unlocked session |
| SQLCipher (page-level encryption of the database) | the database file; whether the WAL, temporary files and backups made by the application are covered must be verified | key in the OS keystore (DPAPI, Keychain, Secret Service) | wheel availability for Python 3.11 on each platform; licence; performance; SQLAlchemy integration; backups and exports still need their own protection |
| application-level field encryption | chosen fields only | as above | breaks queries and indexes on those fields; easy to leave a field out |

The option table above is kept for the record of the assessment.

**Recovery and deletion limits** that any choice must state to the user: a lost key makes the data unrecoverable;
deletion with `VACUUM` removes data from the live database but not from older backups until they rotate out, not
from exported files, and not reliably from flash storage (wear levelling), where only encryption with key
destruction removes it. **Platform compatibility:** verified on Windows only. On another platform there is no key protector, and the
store refuses to open (`key_protector_unavailable`) rather than storing keys unprotected.

## 4. Regulatory and legal considerations (applicability only; not a compliance claim)

Technical controls alone do not establish compliance with any law, and this document does not claim compliance.
The notes below identify what may apply, given the **current intended use**: a research prototype that indicates
stress-like physiological patterns, runs locally and makes no diagnostic claim. The sources were checked on
2026-12-12, and each item needs review by qualified counsel before any deployment beyond the development team.

| framework | applicability to the current local prototype | what would change it |
|---|---|---|
| India, Digital Personal Data Protection Act 2023 and DPDP Rules 2025 | The Rules were published in the Gazette (G.S.R. 846(E), dated 13 November 2025). Rule 1 brings Rules 1, 2 and 17-21 into force on publication, Rule 4 one year later and Rules 3, 5-16, 22 and 23 eighteen months after publication. In local-only operation the project receives no personal data. Whether the individual's own use is exempt, and the project's status if it ever receives data, are to be assessed | a hosted service, telemetry to the developers, or a study with participants (the team would then act as a Data Fiduciary for that study's data) |
| EU GDPR | Applies to processing of personal data within its territorial scope. Data on physiological state is likely "data concerning health" (Art. 4(15)), a special category under Art. 9. Local processing by the user, with nothing sent to the project, is not processing by the project | distribution to EU users with any server-side processing or support access to data |
| US HIPAA | Applies to covered entities and their business associates. HHS guidance states that an app chosen by a consumer and not provided on behalf of a covered entity is generally not subject to HIPAA. P4 is neither | integration with a provider or health plan. Other US rules (for example FTC rules on health data) would need separate assessment if the product were distributed in the US |
| medical-device regulation | Qualification depends on **intended purpose**. The FDA's *General Wellness: Policy for Low Risk Devices* guidance was reissued on 6 January 2026. The EU qualifies and classifies software under MDR 2017/745 Annex VIII Rule 11 (MDCG 2019-11 rev.1, June 2025). India regulates medical devices, including software, under the Medical Devices Rules, 2017. **No regulatory assessment has been made.** The product's wording deliberately avoids diagnostic or clinical claims | any claim to detect, diagnose, monitor or treat a condition (for example anxiety or panic), clinical use, or marketing as a health device |
| research ethics | Human recordings require institutional ethics (IEC) approval before use as study data (implementation-status.md) | - |

Sources:
- DPDP Rules, 2025: Gazette of India G.S.R. 846(E), <https://www.meity.gov.in/static/uploads/2025/11/53450e6e5dc0bfa85ebd78686cadad39.pdf>; PIB explainer, 17 November 2025, <https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf>
- GDPR Art. 4(15) and Art. 9: <https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng>
- HHS, health apps and HIPAA: <https://www.hhs.gov/hipaa/for-professionals/privacy/guidance/access-right-health-apps-apis/index.html>, <https://www.hhs.gov/hipaa/for-professionals/special-topics/health-apps/index.html>
- FDA, General Wellness: Policy for Low Risk Devices (January 2026): <https://www.fda.gov/media/90652/download>
- EU MDCG 2019-11 rev.1: <https://health.ec.europa.eu/medical-devices-sector/new-regulations/guidance-mdcg-endorsed-documents-and-other-guidance_en>
- OAuth: RFC 9700 <https://www.rfc-editor.org/info/rfc9700/>, RFC 8252 <https://www.rfc-editor.org/info/rfc8252/>, RFC 7636 <https://www.rfc-editor.org/info/rfc7636/>

## 5. Repository hygiene

- No secrets, personal identifiers, participant-level WESAD data or sensitive logs are committed. Contract examples
  and test fixtures are synthetic: they derive from the repository's synthetic telemetry fixtures and use fixed ids.
- `software/backend/.gitignore` excludes the virtual environment, caches, coverage output, databases (`*.db`,
  `*.db-wal`, `*.db-shm`, `*.sqlite3`), `var/`, `exports/` and `logs/`.
- Logs written during tests go to captured standard error only.

## 6. Verification of security controls

| control | test or check | status |
|---|---|---|
| loopback only, enforced twice (configuration validation and `serve`); no exposure setting exists | `test_settings.py`, `test_serve_process.py`; mutants M29, M39 | passing |
| exit status reports what happened (clean stop 0, incomplete shutdown 1, invalid configuration 2, no start 3) | `test_serve_process.py`; mutant M40 | passing |
| unknown configuration refused | `test_settings.py`; mutant M36 | passing |
| Host allow-list (including a missing Host header and IPv6 forms) | `test_http_api.py`, `test_boundary_paths.py`; mutants M30, M38; live smoke test | passing |
| body size limit (declared, streamed and chunked bodies; client disconnect) | `test_http_api.py`, `test_boundary_paths.py` | passing |
| no device-control operation | `test_contracts.py` | passing |
| planned endpoints not served | `test_contracts.py`; live smoke test (404) | passing |
| log redaction, exception frames, unmatched paths | `test_runtime_support.py`, `test_http_api.py`; mutants M27, M28, M35 | passing |
| BLE fail-closed admission | gate and compatibility tests; mutants M01-M23, M26, M31 | passing |
| every EVENT kind maps to the canonical model; unknown kinds refused | `test_event_mapping.py`; mutant M37 | passing |
| record identity: no merge across reused boot ids, no merge of identical consecutive observations | `test_record_identity.py`; mutants M41-M46 | passing |
| time bounds never narrower than the inputs allow | `test_time_bounds.py`; mutants M31, M47 | passing |
| encryption at rest: canaries with positive controls; wrong key, plain driver and driver without encryption refused | `test_persistence_engine.py`, `test_persistence_store.py`; mutants M59, M60 | passing |
| key ring: binding, tampering, wrong protector, rotation, no leakage | `test_security_keys.py`; mutant M61 | passing |
| fail-closed opening, never recreated, integrity, restore checks | `test_persistence_store.py`, `test_telemetry_services.py`; mutants M64-M66, M72-M74 | passing |
| storage location checks | `test_security_paths.py`; mutants M62, M63 | passing |
| idempotency, conflicts, origin isolation, crash boundaries | `test_persistence_store.py`, `test_persistence_crash.py`, `test_persistence_properties.py`; mutants M67-M70 | passing |
| cursor integrity, scope, expiry | `test_sync_feed.py`; mutants M71, M76-M80 | passing |
| gateway containment, physical collection refused | `test_gateway.py`, `test_bleak_adapter.py`; mutants M84-M87 | passing |
| no key, peer address or physiological value in logs, output or files of a full session | `test_security_end_to_end.py` (with positive controls) | passing |
| dependency audit | pip-audit on both locks | see the test record of 18 Dec 2026 |
| static analysis | bandit on `src` and `tools` | no findings |
| authentication, authorisation matrix, rate limits, WebSocket checks, export and deletion (ADR-B11 conditions 1-20) | security milestone | planned |
| encryption at rest on platforms other than Windows | later milestone | not supported (store refuses to open) |
