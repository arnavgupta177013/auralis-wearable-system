# Consent, privacy and retention: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-25 and 2026-12-26 |
| branch, base | `feature/consent-privacy-retention-api`, from `main` at `9f10578` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs), mains power |
| backend environment | CPython 3.11.6; dependencies and lock files unchanged from `9f10578` |
| evidence class | **HOST** only: synthetic records, simulated transports, a synthetic user and synthetic application clients, in process and over loopback, temporary encrypted stores. No radio, device, participant recording or research data set |
| scope | `list_consents`, `grant_consent`, `withdraw_consent`, `get_privacy_summary`, `replace_retention`; the enforcement of consent; the scheduled retention; schema revision `0006_consent_privacy` |
| source verified | `software/backend`, SHA-256 over the sorted list of file hashes `d5e177cb4a35d8bc4672c151e06905c7526a2439a3d490900dc1296bb4fa200d`, the same before and after every suite, check and measurement below. An earlier version, `7ad3e8c2737c8f530adadf2c2f17d39accb9b998036220f59e96f80eaaa1b3c7`, was verified in the same way and then reviewed independently; section 2.1 says what the review changed. The version corrected then, `e02afadc6984e79d01850a87b786e8225a4d87be8af15d9e1f32dc259dfc6ee9`, was verified and reviewed again; section 2.2 says what that changed. No figure of those versions is used in sections 3 to 5 unless it is named |

Nothing here is clinical, hardware, network, legal or production evidence. No separate adversarial security review was made.

**The texts of the consent notices are drafts.** Nobody has approved their wording. Consent in the application is a setting
of the local user; it is neither the consent of a research participant nor the approval of a study by an ethics committee.

## 1. What was built

| requirement | realisation | main tests |
|---|---|---|
| purposes `local_storage`, `analytics`, `export`, each decided on its own; no record is no consent | `persistence/consent.py` | `test_consent_persistence.py`, `test_privacy_api.py` |
| consent belongs to the local user, not to a client, credential or device | one subject in the store; no client is named | `test_privacy_api.py`, mutants M520, M604 |
| the version of a notice is a constant of the release, pinned to its text and published | `domain/notices.py`, `contracts/catalogue/consent-notices.json` | `test_consent_notices.py`, `test_privacy_api.py` |
| nothing is recorded without consent | decided in the transaction of every batch, and before every connection and note | `test_storage_consent.py`, `test_privacy_service.py` |
| analytics only with consent, also when it ends while they are computed or wait | `analytics/consent.py`, `analytics/service.py` | `test_analytics_consent.py`, `test_analytics_bounds.py`, `test_privacy_service.py` |
| an operation uses the consent under which it was admitted, never a later one | `persistence/consent.py` (`admit`), `sessions/service.py`, `devices/service.py`, `gateway/service.py` | `test_consent_admission.py` |
| a decision takes effect in a fixed order and survives a client that disconnects; after a withdrawal has begun nothing is stored, whether or not the withdrawal could be | `privacy/service.py`, `persistence/store.py` | `test_privacy_service.py`, `test_withdrawal_boundary.py` |
| a withdrawal the database did not take survives the end of the process, if any file could be written; a damaged file ends every grant | `persistence/withdrawals.py` | `test_withdrawal_durability.py`, `test_withdrawal_file.py` |
| a client can tell what it knows after a `503` or no answer, and repeats no decision by itself | `api/privacy.py`, the published description, the frontend guide | `test_withdrawal_failures.py`, `test_consent_reconciliation.py` |
| a restored or exchanged database brings no consent back | `persistence/store.py`, `auth/service.py` | `test_consent_persistence.py`, `test_privacy_api.py` |
| what the gateway holds, only as far as the client may see it, in one committed state | `persistence/privacy.py`, `privacy/service.py` | `test_privacy_api.py`, `test_privacy_snapshot.py` |
| recordings older than the limit of the user are deleted, whole and in small steps | `persistence/retention.py`, `privacy/retention.py` | `test_retention_persistence.py`, `test_retention_job.py` |

The rules are specified in [application-api-contract.md](../application-api-contract.md) section 1.5, the choices in
[backend-architecture-decisions.md](../backend-architecture-decisions.md), the use by an application in
[frontend-privacy-consent-integration.md](../frontend-privacy-consent-integration.md). Paths, scopes, operation
identifiers, success codes and models are those that were planned. 36 operations are served and 14 planned, 50 in all; the
health endpoints are not counted. Compared with `9f10578`, 31 of the operations served before and all 14 planned ones are
identical in the published contract. The other two of the 33, `request_connection` and `create_session_annotation`, now say that they
need consent and can answer `consent_required`.

## 2. Defects found while developing

| found by | defect | correction |
|---|---|---|
| probe of the cost of deleting, on 30 days of records | **older than this work:** `records.conflict_of` had no index, so SQLite read every record for each one it deleted: 6.8 s per record. The manual `storage-retention` had the same cost | a partial index in revision 0006; 1.8 ms for three records; `test_conflicting_records_are_deleted_through_an_index` |
| complete suite | a note that was being stored when the application stopped was refused as "stopping" | the admission is decided once |
| mutation check | thirteen new mutants survived at first. Five named the wrong test. The others showed what no test proved: that the application itself runs the retention, repeats a lost withdrawal and stores one when it stops; that evidence of a lost record under one consent is kept when that under an earlier one is refused; that a missing anchor ends the consents also without clients; and that conflicting records are counted | tests added, and four strengthened |
| coverage | `privacy/service.py` had 89.58 % of its branches | six more tests: another purpose while a withdrawal is missing, a repeated withdrawal, no list and no summary while a state is unknown, no open store, an unexpected defect |
| review of the finished source | a client that disconnected while `list_consents` wrote a withdrawal that had failed before left it noted as missing, although it was stored: the shutdown reported it as lost, and it could have been written again in the place of a later decision. The maintenance task had the same defect when it was stopped | such a write is owned by the service like a decision; `test_a_missing_withdrawal_whose_repetition_is_cancelled_is_not_repeated_again`, M605, M606 |

Defects of the test tools (a refresh cookie sent twice, a reconnection within the 5 s pause, a retention run outside the
supervised task) were corrected before the source was frozen. No result measured with them is used here.
The script of the runtime-only installation check was corrected after that: it sent more writes at once than the rate limit
allows, and expected 403 where 503 is right because no store is open. The source did not change, and the check was repeated.

### 2.1 Independent source review

The review of the first version raised six findings. Each was first reproduced against the unchanged source with tests that
stop the operation at the step in question; they pass now, one of them extended for the last row of finding B. None was disproved. Two parts of the first finding were
not confirmed: a worker that waits between two attempts did not come back with a new consent, and a repeated note was
answered as documented.

| finding | reproduced | correction |
|---|---|---|
| A. The consent was read where it was used, after the waits of an operation. A note, a connection request and the first connection of a registration that had begun without consent, or under one that was withdrawn, used a consent given meanwhile | 15 of 35 tests failed | the revision is taken at the admission and handed on |
| A, found beside it: a worker that waited for its place still connected after a withdrawal, and a device whose connection was just opening was still read | among those 15 | both stop; the connection is closed unread |
| B. While a withdrawal was being written or had failed, queued and repeated batches, evidence of losses and notes were stored, because their transactions asked only the row | 10 of 18 | every transaction asks the row and the register |
| B, found beside it: a batch that was stored although the result of its commit was lost was reported as lost, with a gap, if the store was full at the repetition or every repetition failed | 1, and 2 later | the store is asked for the batch before a loss is recorded |
| C. After a failed withdrawal the next start found the older grant in force | a process ended and the store was opened again | a file beside the database, written first, applied by the next start |
| D. The summary joined consents, counts and retention of different moments, and could show a consent that had been withdrawn before the answer | 16 of 19 | one snapshot, compared with the consents in force after the read |
| E. A repeated note was returned after its session had expired, if that happened between the access check and the read | 2 of 8 | the session is found again in the snapshot that reads the note |
| F. The published texts said that nothing is processed after a `503`. A request that is refused before it reaches the operation changes nothing, and the gateway goes on | 3 texts; three requests refused at the door | texts, messages, readiness and a rule for clients |

Developing the corrections, the complete suite found two effects of the first draft: a store that closes read the consents
although nothing was missing, which an older schema does not have, and a store whose key had been rotated permitted no more
writes in that process. Both were corrected before the source was frozen. Existing tests were adapted in
five places: two stand-ins and one call take the new argument, and two expectations name the new state of a withdrawal that
is not stored. Two more tests got additional assertions after the mutation check (section 4). No assertion was removed.

### 2.2 Closure of the consent review

A second review left two concerns about the corrected version (`e02afadc6984e79d01850a87b786e8225a4d87be8af15d9e1f32dc259dfc6ee9`).
Both were confirmed against the unchanged source before anything was corrected.

| finding | reproduced | correction |
|---|---|---|
| G. The guide told a client to repeat a withdrawal by itself if the list showed the same `changed_at` as before. The time does not identify a grant (two grants can have the same one), and another client can grant between the reading and the repetition, which then ends the newer decision unasked | 6 of 6 tests failed | a client repeats no decision by itself; if the list still says `granted` after a withdrawal, it says that the withdrawal is not confirmed and asks the user |
| G, found beside it: the documents said that a grant answered with 503 permits nothing. If the result of the commit was lost, it can be in force | among those 6 | documents and published description corrected; the message tells a certain failure from an unknown outcome |
| H. A file of outstanding withdrawals that was damaged but still readable as JSON (an empty set, a lower revision, another purpose, a purpose or the whole set named twice, a version of another type) was believed, and the withdrawn consent was in force again | 10 of 10 tests failed | the file carries a SHA-256 and is believed only if it is, byte for byte, what the application writes for the entries read from it; otherwise every grant ends |
| H, found beside it: deeply nested content ended the start with an unexpected error, and a very high revision made later grants fail | among those 10 | both are treated as damage |
| H, found beside it: a process that ended just before the replacement of the file left the complete new one under a temporary name, which the next start ignored | a test of the reviewed version expected it | the start reads such a file by the same rules |

What the start concludes now is specified in [backend-architecture.md](../backend-architecture.md) section 6.12. A file of the
first form, without a checksum, was never released; what it names is withdrawn and every other grant ends.

`test_withdrawal_file.py` (75 tests) and `test_consent_reconciliation.py` (26) were added. Six existing tests were adapted:
one expected that a process ending just before the replacement leaves the grant in force, and now expects the withdrawal; two
use the new form of the file; three compared the answer of the old rule for clients, and now compare the stored state. The
helper with the old rule was removed together with that rule.

## 3. Automated verification

| check | result |
|---|---|
| complete suite, three fresh environments installed from the locked files with hashes | 3 x 2,747 tests passed, none skipped; warnings are errors |
| coverage of the first of them | statements 11461/11521 = 99.48%; branches 2435/2474 = 98.42%; critical files: 92 (74 with branches), each at least 92 % of its branches; lowest: `ble/gate.py` 93.45% |
| concurrency, cancellation, consent, retention, start and shutdown tests, 15 repetitions in 11 groups | 165 of 165 runs passed |
| crash injection: writer killed at random points, five independent stores with their own seeds | 10,000 batches, 240 kills: every acknowledged record present once, no orphan |
| `ruff check`, `ruff format --check` | All checks passed!; 232 files already formatted |
| `mypy` strict | Success: no issues found in 126 source files |
| `bandit` | no issue |
| `pip check`, `pip-audit` of the runtime, development and BLE lock files | no broken requirement, no known vulnerability |
| `export-contracts --check`, `check-config` | passed |
| installation of the runtime dependencies alone, from built wheels: `serve` over loopback, consent and retention included | 54 of 54 checks passed |
| demonstrations: authentication, devices, sessions, analytics, ingestion pipeline, and the 18 steps of consent and retention | passed |
| BLE reference client in its own environment | Ran 5 tests, passed; environment unchanged |
| session benchmark, whose support code changed | runs to the end; no measurement is taken from it |

## 4. Mutation check

| step | result |
|---|---|
| control: every distinct test selection on the unmodified source | 333/333 pass; slowest 234 s of the 300 s limit; the slowest one ran alone |
| mutants | 666/666 killed by a failing test; working tree unchanged |

M1 to M510 keep their meaning. The places that 18 of them change had moved, and one named a test that was renamed; they were
expressed again. M511 to M607 concern this work: absent, withdrawn, obsolete, restored and foreign consents, revisions,
batches, evidence, connections and notes without consent, the order of a withdrawal, cancelled and failed changes, shutdown,
what the summary counts and to whom, limits, expiry, the job and its clock, the upgrade, and a consent that comes back with a
renewed credential or stays in a cache. Ten of these and older ones (M67, M515, M522, M527, M528, M534, M541, M545, M552,
M555) change the same rule at its new place, and M335 has a new test. M608 to M651 concern the corrections of section 2.1:
the consent at the admission, a withdrawal that is not stored, batches whose result was lost, the file beside the database,
its limits and what is said about them, the summary, the repeated note, and the answers. M652 to M666 concern section 2.2: what
is believed of the file, its interrupted replacement, and what is said about a grant that failed.

The first complete campaign after the review of section 2.1 killed 646 of 651. Two mutants were wrong in the table (M257 ran the tests
of another mutant, M552 did not compile), and three showed tests that the corrections had weakened (M334, M335, M596). The
table and the tests were corrected. For section 2.2 four mutants were expressed again, because the line they change had moved
or had another form: M527, M624, M627 and M637. M637 survived a first run, since its test now failed to reach that line; it names
the test that does. Everything in sections 3 to 5 was run on the final source.

## 5. Performance

The limits were written down before the first measurement. **Approved** ones come from
[backend-verification-strategy.md](../backend-verification-strategy.md) section 2; **proposed** ones are values of this
work that nobody has approved. Measurements ran one after another, on mains power, with an average
processor load of 4 to 6 % before each of them: no other work of this project ran, but Windows and the open programs of the
computer did. In all of them the consent is that of a synthetic user, given through the operation.

**Every approved limit is met**, in every pass (74 checks). Of the proposed limits these are **missed**: long summaries: summary of 20,000 episodes in `fragmented`, p95.

### 5.1 Request workload of the REST criterion

30 days of one device (527,370 records), one simulated device streaming, 5 requests per second, one minute of warm-up,
10,000 measured requests per pass: 60 % live snapshots, 20 % pages of 200 windows, 10 % analytics of a 24-hour session,
2 % trends and 8 % others. The application is served by uvicorn on a loopback socket.

| operation (requests per pass) | server p50, ms | server p95, ms | server p99, ms | client p95, ms |
|---|---|---|---|---|
| `get_device_live` (6,000) | 4.2 / 4.3 | 5.9 / 6.6 | 17.9 / 18.1 | 8.0 / 8.7 |
| `list_session_inferences` (2,000) | 15.8 / 15.9 | 25.0 / 26.5 | 32.8 / 34.8 | 29.4 / 31.8 |
| `get_session_analytics` (1,000) | 28.0 / 28.4 | 39.1 / 42.8 | 48.1 / 57.6 | 40.9 / 44.6 |
| `get_trends` (200) | 14.8 / 15.0 | 24.3 / 26.1 | 27.6 / 37.3 | 26.1 / 27.8 |
| `get_session` (100) | 4.7 / 4.7 | 6.2 / 7.1 | 17.7 / 18.6 | 8.0 / 9.7 |
| `list_sessions` (100) | 13.5 / 13.6 | 18.0 / 23.6 | 25.4 / 26.1 | 19.5 / 25.4 |
| `list_session_status` (100) | 24.0 / 24.6 | 37.8 / 35.9 | 44.7 / 44.9 | 43.3 / 40.4 |
| `list_session_events` (100) | 12.0 / 12.1 | 22.5 / 22.0 | 27.4 / 24.7 | 25.2 / 24.0 |
| `list_session_gaps` (100) | 6.3 / 6.2 | 10.2 / 7.8 | 19.0 / 18.8 | 12.2 / 10.0 |
| `list_session_annotations` (100) | 3.5 / 3.6 | 4.3 / 4.8 | 10.8 / 10.4 | 6.4 / 7.2 |
| `create_session_annotation` (100) | 14.6 / 13.1 | 17.4 / 20.7 | 23.1 / 36.0 | 19.5 / 22.2 |
| `list_devices` (100) | 5.3 / 5.3 | 6.4 / 7.6 | 20.0 / 19.1 | 8.5 / 10.1 |
| **all** (10,000) | 4.7 / 4.7 | 28.4 / 29.1 | 36.8 / 39.6 | 30.6 / 31.8 |

Two figures: first and second pass, each in a new process on a new copy of the database.

| criterion | status | limit | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| p95 of all requests, server side | approved | ≤ 100 | 28.44 | 29.06 | yes |
| analytics answers without valid windows | approved | ≤ 0 | 0 | 0 | yes |
| working set of the last five minutes over that of the first five after the warm-up | proposed | ≤ 0.1 | 0.0356 | -0.3405 | yes |
| p95 of every operation, server side | approved | ≤ 150 | 39.06 (`get_session_analytics`) | 42.76 (`get_session_analytics`) | yes |
| p95 of all requests, as the client sees it | approved | ≤ 100 | 30.62 | 31.85 | yes |
| answers with another status than expected | approved | ≤ 0 | 0 | 0 | yes |
| completed requests per second, of the target | proposed | ≥ 0.99 | 1 | 1 | yes |
| every emitted window stored once | approved | all | 60 windows, 60 distinct, 0 conflicts, 0 lost; 412 windows, 412 distinct, 0 conflicts, 0 lost | 60 windows, 60 distinct, 0 conflicts, 0 lost; 412 windows, 412 distinct, 0 conflicts, 0 lost | yes |
| notification to commit during the requests, p95 | approved | ≤ 1 | 0.297 | 0.2913 | yes |
| notification to commit, maximum | approved | ≤ 2 | 0.3108 | 0.3125 | yes |
| increase of that p95 over the baseline | proposed | ≤ 0.05 | 0.0229 | -0.0006 | yes |
| peak working set | approved | ≤ 300 | 133.5 | 132.4 | yes |
| p95 with 4 concurrent readers | proposed | ≤ 150 | 107.3 | 90.78 | yes |

Mixed reads by several clients at once, client p95 in ms: 1 reader 23.3 / 19.5; 4 readers 107 / 90.8; 16 readers 322 / 271. No request failed. No limit is set for 16 readers.

The slowest single request took 84 ms in the first pass and 86 ms in the second. The first version of this work had, in one of its three passes, single requests of up to 7.8 s, whose cause was not proven. That did not occur again in these passes, which does not explain it.

### 5.2 Consent, privacy summary and retention

| criterion | status | limit | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| list_consents and get_privacy_summary (a route) | approved | ≤ 150 | 4.294 | 4.208 | yes |
| grant, withdrawal, retention (a route) | approved | ≤ 150 | 14.19 | 14.1 | yes |
| the consent asked in memory | proposed | ≤ 0.1 | 0.0008 | 0.001 | yes |
| the consent asked in a transaction | proposed | ≤ 2 | 0.1681 | 0.1427 | yes |
| credential renewal between changes of consent | approved | ≤ 150 | 21.39 | 21.98 | yes |
| audit rows of a purpose after 1,000 changes | proposed | ≤ 250 | 250 | 250 | yes |
| database growth by those changes | proposed | ≤ 1,000,000 | 0 | 8240 | yes |
| withdrawal while four devices stream | proposed | ≤ 2,500 | 153.9 | 200.8 | yes |
| rows added after the answers | proposed | ≤ 0 | 0 | 0 | yes |
| notification to commit, p95, beside the job | approved | ≤ 1 | 0.3045 | 0.3341 | yes |
| the same, maximum | approved | ≤ 2 | 0.3045 | 0.3341 | yes |
| requests beside the job (a route) | approved | ≤ 150 | 28.01 | 28.17 | yes |
| windows lost, repeated or not committed | approved | ≤ 0 | 0 | 0 | yes |
| time the job takes for a session of 24 hours | proposed | ≤ 600 | 11.06 | 11.06 | yes |
| stop during the job (the shutdown limit) | approved | ≤ 10 | 0.079 | 0.089 | yes |
| rows of expired sessions after the next run | proposed | ≤ 0 | 0 | 0 | yes |
| answers with another status than expected | approved | ≤ 0 | 0 | 0 | yes |
| the job ended and deleted every expired session | validity | all | completed, 5 | completed, 5 | yes |
| records stored before each withdrawal, at least | validity | all | 44 | 44 | yes |

| request, one client, client side | p50, ms | p95, ms | max, ms |
|---|---|---|---|
| list_consents | 1.8 / 1.7 | 2.8 / 2.0 | 3.3 / 2.1 |
| get_privacy_summary | 3.7 / 3.6 | 4.3 / 4.2 | 21.9 / 5.2 |
| grant and withdraw analytics | 10.4 / 10.9 | 13.3 / 14.1 | 14.9 / 22.7 |
| grant and withdraw local_storage | 9.5 / 9.1 | 14.2 / 14.0 | 308 / 15.3 |
| grant repeated | 2.3 / 2.3 | 2.9 / 2.8 | 3.8 / 3.3 |
| replace_retention | 5.5 / 5.5 | 6.1 / 6.1 | 9.6 / 9.1 |
| credential renewal alone | 11.5 / 13.0 | 13.5 / 16.5 | 16.7 / 21.5 |
| credential renewal between changes | 19.4 / 18.3 | 21.4 / 22.0 | 26.0 / 37.4 |

### 5.3 Analytics, long summaries and ingestion

**Analytics.**

| criterion | status | limit | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| summary of a 24-hour session | proposed | ≤ 100 | 37.93 | 33.57 | yes |
| summary of a 30-day session | proposed | ≤ 1,000 | 783 | 773.3 | yes |
| 7 days by the hour, 30 days by the day | proposed | ≤ 150 | 25.71 | 21.6 | yes |
| 366 hours, 366 days | proposed | ≤ 200 | 29.59 | 33.2 | yes |
| ranges and devices without records | proposed | ≤ 25 | 6.121 | 9.736 | yes |
| failed requests, in every section | proposed | ≤ 0 | 0 | 0 | yes |
| working set after 1,000 summaries | proposed | ≤ 0.1 | -0.0111 | 0.0001 | yes |
| commit p95 with revision 0005 over without | proposed | ≤ 1.1 | 1.082 | 1.063 | yes |
| size of what revision 0005 added over that of the store | proposed | ≤ 0.05 | 0.0232 | 0.0232 | yes |
| every window emitted during the reads stored once | approved | all | 12 (`windows`) | 12 (`windows`) | yes |

The ratio of the commit times compares the store with and without what revision 0005 added for the analytics; both sides contain this work. It was 1.08 and 1.06, and 1.03 to 1.12 in eight earlier passes. The limit is a proposal.

**Long summaries beside other requests** (one pass; a session of 30 days and one that is fragmented).

| criterion | status | limit | observed | met |
|---|---|---|---|---|
| p95 of the ordinary requests, server side | approved | ≤ 100 | 42.55 (`fragmented`) | yes |
| p95 of every ordinary operation, server side | approved | ≤ 150 | 92.66 (`refresh_session`) (`cancelled`) | yes |
| slowest ordinary request, server side | proposed | ≤ 1,000 | 138.4 (`cancelled`) | yes |
| notification to commit, p95 | approved | ≤ 1 | 0.3228 (`fragmented`) | yes |
| notification to commit, maximum | approved | ≤ 2 | 0.3602 (`cancelled`) | yes |
| increase of that p95 over `normal` | proposed | ≤ 0.05 | 0.03794 (`fragmented`) | yes |
| windows lost, repeated or not committed | approved | ≤ 0 | 0 (`repeated`) | yes |
| answers with another status than expected | approved | ≤ 0 | 0 | yes |
| how late the event loop wakes up, p99 | proposed | ≤ 50 | 25.79 (`fragmented`) | yes |
| peak working set | approved | ≤ 300 | 157.8 (`normal again`) | yes |
| reader connections never taken by summaries | proposed | ≥ 1 | 3 | yes |
| summary of 20,000 episodes in `fragmented`, p95 | proposed | ≤ 3,000 | 4447 | **no** |
| reads or connections still held after a scenario | proposed | ≤ 0 | 0 (`repeated`) | yes |
| stop while four summaries run | approved | ≤ 10 | 0.715 | yes |
| what the stop left unfinished, or windows it lost | approved | ≤ 0 | 0 | yes |

The limit for the largest summary was missed before as well: 4.0 s, which the owner accepted as a documented limitation, and 3.6 s with the version of section 2.1. The 4.4 s here are the highest so far, from 32 requests with a median of 2.3 s (2.0 s before). The code that computes summaries is the same as in that version, and the other summaries of this stage took 3 to 6 % longer at the median as well; the cause was not examined.

**Ingestion pipeline with four devices** (`ingestion_benchmark.py`, criteria fixed for the gateway milestone).

| criterion | observed | met |
|---|---|---|
| every record stored once, accelerated | yes | yes |
| faster than real time, at least 10 times | 268 times | yes |
| peak working set at most 300 MB, growth at most 25 MB | 89.6 MB, 4.4 MB | yes |
| queues never full | 0 times full or overflowed | yes |
| reconnected within 5 s after a lost link | 1.08 s at most; the windows missed meanwhile are recorded as gaps | yes |
| storage fault: every lost record is in a gap, recovery by the next attempt | 108 of 120 records lost during the injected fault, 108 in gaps; recording again 6.0 s after its end | yes |
| notification to commit, p95 at most 1 s, maximum at most 2 s | 0.301 s, 0.342 s | yes |
| at most 10 % of one core in real time | 2 % | yes |
| windows sent and stored in real time | 241, 241 | yes |

**Device operations** (`device_api_benchmark.py`, one pass): 35 of 35 limits met.

### 5.4 Upgrade of a store with 30 days

Copies of two 30-day stores of revision `0005_session_analytics` were opened twice (527,370 and 527,196 records, 1,317 and 1,317 MB; 30 sessions and one session). The start that upgrades took 66 and 68 s, with the backup it writes first; the next start 25 and 27 s. A digest over every row of every older table was the same before and after, except one new entry of the store's own event log. Afterwards there was no consent, no limit, `quick_check` was ok and no foreign key was violated. The databases had 1,317 and 1,317 MB. The source files were not changed.

## 6. Limitations

- **A withdrawal after a backup is not in that backup.** After its restore the purpose is `not_asked`: nothing is permitted,
  but the user is asked again and not told that they had refused.
- A database file that somebody copies into the directory by hand is recognised only by the anchor of the credentials. If
  no credential changed between the two, it is taken for the current one.
- **A withdrawal that neither the database nor the file beside it could take is lost when the process ends**: the older grant
  is then in force again. While the process runs nothing is stored under it, and the answer, the readiness, the log and
  the stop say `unprotected`. The same holds for a process that ends before the file was written; nobody was told then
  that the withdrawal was in force.
- Processes were ended at each step of a withdrawal. A sudden loss of power was not tested; the file is flushed to the disk
  before it is relied on, as far as the operating system and the disk do what they report.
- The checksum of that file finds accidents, not intent. Whoever has the rights of the user can write another one, delete it,
  or put the whole storage directory back to an earlier state. None of these is recognised.
- A damaged file ends every grant, also those that nobody withdrew: the user is asked again.
- A request that was still on its way when a client read the list can take effect afterwards. The list then shows the later
  state, and only a new reading finds it.
- A withdrawal waits for a change of consent or retention that is being written before it. Until its turn it is not in force.
- If the result of a commit is lost and the database cannot be read either, a stored batch is reported as lost and gets a
  gap that is not needed.
- Backups keep what they hold until they are replaced, also recordings that retention has deleted since. The database file
  does not shrink; freed pages are overwritten and used again. This is not a claim of forensic erasure.
- Retention deletes sessions. The registration of a device, the times of its connections that belong to no session, the
  audit and the change feed's tombstones stay.
- A clock that was wrong before the application started cannot be recognised. One that changes while it runs is.
- `logs_days` is stored and reported, and nothing acts on it: the backend writes its log to standard error only.
- A credential with limited access sees an estimate of the size of its own records, not the size of the database.
- Any client with the scope `write` can give a consent. Whether the user was in front of it is not checked.
- All figures come from one computer.

## 7. Not done

Export and deletion operations, the real-time stream, synchronisation, preferences, notifications and the simulator stay
planned. The consent for export is stored and can be asked with the same mechanism; no operation uses it. Physical
Bluetooth collection stays refused in code. Nothing was run against a device or on data of a person.

## 8. Reproduce

From `software/backend`, with the locked development environment:

```
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe tools\mutation_check.py --control --jobs 3 (one selection needs most of its time limit: repeat it alone if it is stopped)
.venv\Scripts\python.exe tools\mutation_check.py --jobs 5
.venv\Scripts\python.exe tools\privacy_api_demo.py
.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --data D:\history
.venv\Scripts\python.exe tools\session_workload_benchmark.py --data D:\history --out workload.json
.venv\Scripts\python.exe tools\privacy_api_benchmark.py --daily D:\history --out privacy.json
```
