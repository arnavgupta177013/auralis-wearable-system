# Backend security and privacy threat model

| item | value |
|---|---|
| scope | the local backend (`software/backend/`), its BLE link to the P4 wearable as seen by the gateway, the planned API, storage and frontend interface |
| out of scope | firmware internals (covered by [ble-communication-protocol.md](ble-communication-protocol.md) section 4), the operating system, physical attacks on the wearable |
| status | controls marked **implemented** are in this foundation and tested; **planned** controls are design for the named milestone |
| data classification | physiological records, model outputs, device identity tied to a person and annotations are **sensitive personal data** (health-adjacent). Operational logs must contain none of them |

## 1. System and trust boundaries

```mermaid
flowchart LR
    W["Wearable (P4)"] -- "BLE, LESC Just Works, bonded, encrypted\n(no MITM protection)" --> G
    subgraph host["User's computer (trust: the OS account)"]
        G["Gateway / backend\nloopback :8765"]
        DB[("SQLite file\n(planned)")]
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
3. **disk**: the database and exports;
4. **network**: none in this release. A non-loopback bind is refused in code (ADR-B05) until the security
   milestone has implemented and adversarially verified ADR-B11.

## 2. Threats and controls

| id | threat | impact | implemented controls | planned controls | residual risk |
|---|---|---|---|---|---|
| T-BLE-1 | **device impersonation**: another peripheral advertises the AURALIS service and declares a valid identity | false records admitted as the user's | GATT profile check; fail-closed assessment; identity must match the frozen model and a known hardware pair; same-boot identity conflicts refused; records must agree with the assessment | bonded-peer binding: a registered `device_id` accepts only its bonded address; revocation | **high on its own merits**: the declaration is not authenticated, so a careful impostor that copies a real DEVICE_INFO is indistinguishable. Mitigated by bonding and registration (planned) |
| T-BLE-2 | **unauthorised pairing / MITM**: an attacker pairs during the bonding window or intercepts pairing | eavesdropping, injection | firmware: pairing window, LESC only, encryption required for DATA (protocol doc section 4); gateway: COMM_DIAG reporting an unencrypted link faults the connection; `security_level_not_verifiable` grants nothing | user guidance: pair only in private, close to the device | **Just Works gives no authenticated MITM protection**; an active attacker within range during pairing can interpose. Encryption protects only against passive eavesdropping after a clean pairing |
| T-BLE-3 | **malformed records**: crafted fragments, lengths, CRC collisions, unknown types | crash, memory growth, wrong values | reference client framing and CRC; bounded reassembly (320 B, 20 fragments, 2 s); unknown types refused; domain validation; per-connection error budgets, then `faulted`; pre-admission buffer of 16 | fuzz the gateway with the firmware's fuzz corpus (security milestone) | low |
| T-BLE-4 | **replay and duplicate records** | duplicated or stale data | transport sequence gap detection; record keys bound to boot, boot generation and (where needed) connection; a re-sent snapshot keeps its key; identical consecutive observations keep separate keys | store by `record_key`: equal key and content = re-delivery (counted), equal key with different content = conflict, kept and flagged, never dropped (backend-data-contracts.md section 4.1) | an attacker who can inject after T-BLE-2 can replay within a boot; detected only as a conflict if the content differs |
| T-BLE-5 | **device and session identity spoofing** across reconnects | records attributed to the wrong boot or device | fresh state per connection; boot transitions classified; identity conflicts refused; status hardware must match the assessment; a reused `boot_id` (first session again, sequences or device time going back) starts a new boot generation | registration binding (T-BLE-1); boot history persisted across gateway restarts | as T-BLE-1. A compatible peer is not an authenticated device (ADR-B11) |
| T-API-1 | **unauthorised telemetry access** by a local process or web page | disclosure of sensitive data | no data endpoint is served; loopback-only bind enforced twice in code (no exposure setting exists); Host allow-list (DNS rebinding); CORS only for exact origins; `no-store` | ADR-B11 conditions 1-20: short-lived scoped credentials on every `/api/v1` operation, also on loopback; WebSocket tickets | until the security milestone, the API must not be implemented without authentication (rule for the API milestone) |
| T-API-2 | **broken object-level authorisation** (another device's or session's records by id) | disclosure | opaque, non-sequential identifiers | every repository query filters by the identity's accessible devices; tests per operation | one local identity in P4 limits the impact |
| T-API-3 | **injection** (SQL, path, log, header) | data corruption, disclosure | all input validated by Pydantic models (`extra="forbid"`, patterns on ids and cursors); request ids accepted only if harmless; route templates logged, not raw paths | SQLAlchemy bound parameters only (no string SQL); export file names generated, never from input | low |
| T-API-4 | **WebSocket subscription abuse** | resource exhaustion, disclosure | contract limits (4 connections, 8 devices, 256-message queue, 4 KiB messages, idle timeout) | ticket auth, Origin check, per-identity device access, close codes | low after implementation |
| T-API-5 | **cross-origin requests** (CSRF from a web page) | unwanted state changes | CORS exact origins only, none by default; Host check | access credentials sent as bearer headers, which browsers never attach on their own; the refresh cookie is HttpOnly, `SameSite=Strict`, path-restricted, and its requests need an exact `Origin` and a custom header (ADR-B11 conditions 10-11); `Origin` check on the WebSocket | low |
| T-RES-1 | **resource exhaustion** (large bodies, slow clients, device floods) | denial of service | 64 KiB body limit including chunked; bounded gate buffers and budgets; task limit 32; shutdown timeout | rate limits per identity; ingestion queue with backpressure; WebSocket slow-consumer closing | local process can still consume CPU; acceptable for a local service |
| T-LOG-1 | **sensitive information in logs** | disclosure through a less protected channel | redaction of secret, identifier and physiological field names; no bodies, query strings or raw paths; exceptions without messages or paths | file sink with rotation and retention | redaction is name-based; mitigated by logging only named events |
| T-SEC-1 | **secrets exposure** | token forgery or reuse | no secret exists in this release; no hardcoded credential; the repository `.gitignore` excludes `.env`, `.env.*`, `secrets/` and `*.key`; the backend `.gitignore` excludes databases, exports and logs | opaque credentials stored only as hashes in user-only storage; never in the environment dump, logs, errors or URLs; rotation and revocation (ADR-B11 conditions 1-3, 8, 14) | - |
| T-DEP-1 | **dependency vulnerabilities and supply chain** | code execution | hash-locked requirements installed with `--require-hashes`; pip-audit (no known vulnerabilities, 2026-12-12); bandit clean | pip-audit in each milestone's verification; scheduled re-lock | new advisories after the lock date |
| T-DATA-1 | **local database theft** (stolen laptop, backup copies, other OS users) | disclosure of history | none yet (no database); development uses synthetic data only | encryption at rest is a **mandatory requirement** whose mechanism is decided in the security milestone (section 3.1); user-only file permissions; `PrivacySummary.encryption_at_rest` reports the protection actually in place | **SQLite WAL is not encryption**, and no encryption-at-rest capability exists yet. Without it the data is readable by anyone with the files |
| T-DATA-2 | **unauthorised exports** | bulk disclosure | none yet | `export` scope; consent purpose `export`; one job at a time; result expires after 24 h; manifest with SHA-256; exports listed in the privacy summary | an exported file is outside the system's control once downloaded |
| T-DATA-3 | **synthetic or simulated data contaminating physical records** | invalid scientific conclusions | origin decided by flags and transport; simulator records must be SYNTHETIC; synthetic device data refused by default; origin on every record; examples labelled `simulated` | origin-filtered queries and exports; simulator database file separate | low |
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
| encryption at rest | mandatory requirement; mechanism deferred to the security milestone (section 3.1). Not present, not claimed |
| backup and deletion | backups only in the user's data folder, same permissions, 3 kept; deletion with `VACUUM`; the user is told that older backups keep data until they rotate out |

### 3.1 Encryption at rest: assessment (decision deferred; the requirement is mandatory)

No encryption-at-rest capability exists in this foundation, and none is claimed. **SQLite WAL mode is a
journaling mode, not encryption.** Until the mechanism is chosen, implemented and verified, development uses
synthetic data only and no physiological recording of a person is stored by the backend.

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

**Recovery and deletion limits** that any choice must state to the user: a lost key makes the data unrecoverable;
deletion with `VACUUM` removes data from the live database but not from older backups until they rotate out, not
from exported files, and not reliably from flash storage (wear levelling), where only encryption with key
destruction removes it. **Platform compatibility** must be confirmed on the deployment targets before the
decision. The security milestone records the decision as an ADR with these points answered and tested.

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
| dependency audit | pip-audit on both locks | no known vulnerabilities (2026-12-12) |
| static analysis | bandit on `src` | no findings |
| authentication, authorisation matrix, rate limits, WebSocket checks, export and deletion (ADR-B11 conditions 1-20) | security milestone | planned |
| encryption at rest (section 3.1) | security milestone | planned; not present |
