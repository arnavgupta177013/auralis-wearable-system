# Session history, historical telemetry and annotation API: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-23 |
| branch, base | `feature/session-history-annotations-api`, from `main` at `e6446bc` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs) |
| backend environment | CPython 3.11.6; dependencies and lock files unchanged from `e6446bc` |
| evidence class | **HOST** only: synthetic records built from the golden protocol vectors, scripted and simulated transports, synthetic application clients in process and over loopback, temporary encrypted stores. No radio, device, participant recording or research data set |
| scope | the eight session operations, their storage (revision `0004_session_history`), idempotency, cursors and object-level authorisation |
| decisions | amendments of 23 Dec 2026 to ADR-B08 and ADR-B11 ([backend-architecture-decisions.md](../backend-architecture-decisions.md)) |

Nothing here is clinical, hardware, network or production evidence.

Sections 1 to 12 describe the implementation as it was first reviewed. [Section 13](#13-corrections-after-the-independent-source-review)
records the corrections after an independent source review; where the two differ, section 13 applies.

## 1. Contracts and data model

| item | value |
|---|---|
| operations | 50 application operations, unchanged in number: **29 served**, **21 planned** (21 and 29 before). The eight kept their operation ids, methods, paths, scopes and models |
| contract changes | `AnnotationCreate` is published as a schema file; `session_not_found` is now emitted; the descriptions of `ReadinessResponse` and `UserAnnotation` changed; the parameter and error descriptions of the eight operations were completed. No implemented field, type or status changed |
| migration | `0004_session_history`, static, forward only, additive: table `user_annotations`; seven coverage columns on `recording_sessions`, filled in from stored rows in the same transaction; `deletion_audit.annotations_deleted`; indexes on connections, gaps and annotations by session, inference windows by state, status records by device time |
| dependencies | none added or changed |

The semantics are in [application-api-contract.md](../application-api-contract.md) section 1.3.

## 2. Authorisation

| case | `list_sessions` | other reads | `create_session_annotation` |
|---|---|---|---|
| no, expired or revoked credential | 401 | 401 | 401, also for a replay |
| credential without the scope | 403 (`read`) | 403 (`read`) | 403 (`write`) |
| device outside the grant | session absent; naming the device gives an empty page | 404 `session_not_found` | 404, also for a replay |
| origin outside the grant | empty page | 404 | 404 |
| unknown session | - | 404, the same answer | 404, the same answer |
| device revoked | listed, `open: false` | served | accepted |
| device awaiting reauthorisation after a restore | listed | served | accepted |
| grant changed during a traversal | cursor refused (400 `cursor_invalid`) | cursor refused, or 404 | - |
| session removed by retention | absent | 404 | 404, also for a replay |

Every principal of this release is the local operator with access to all devices and origins; the restricted cases were
tested with substituted principals.

## 3. Pagination, idempotency and recovery

- **Traversal.** Rows present throughout a traversal are returned exactly once, for every page size tested, with equal
  order keys, and while ingestion and annotation continue. Rows committed behind the position are not returned by that
  traversal. There is no snapshot isolation across pages.
- **Idempotency.** Tested: retry, other content, other session, other client, concurrent requests, the exact 24-hour
  boundary, access loss, retention, restart and restore.
- **Outcome of a write.** With a response: committed (201) or not committed (every refusal except below). Without a
  response, or with a retryable 503 after submission, the client does not know; repeating with the same key resolves it.
- **Process kill.** A real writer process was ended abruptly (`os._exit`, no clean-up) before the commit (nothing stored) and after the commit but before
  the response (annotation and idempotency record both stored). In both cases a retry with the same key left exactly
  one annotation. Power loss was not tested.

## 4. Storage accounting

Measured with SQLite page accounting over 2 000 rows, indexes included:

| row | bytes |
|---|---|
| annotation, 80 characters, no key | 246 / 246 |
| annotation, 80 characters, with key | 731 / 727 |
| annotation, 500 characters, no key | 733 / 741 |
| annotation, 500 four-byte characters, no key | 4155 / 4149 |
| idempotency record (difference) | 485 / 481 |

- **Enforced:** 500 code points per annotation; the store's size limit (`max_database_bytes`, 2 GiB by default) and free
  disk reserve, checked before every annotation; idempotency records removed after 24 hours (at start and hourly).
- **Estimated, not enforced:** the per-client write rate (2 per second) allows 172 800 annotations a day. That is about
  126 MB a day of 80-character notes with a key, or about 802 MB a day of the largest notes. The rate limiter is
  in memory and starts again with the process, so these are rate-derived estimates, not limits.
- **Open decision:** an authorised client can fill the store within days, after which arriving telemetry is lost and
  counted. Options: keep the store limit only (as implemented); a cap per session (10 000 of the largest notes are
  about 46 MB); or a lower write rate for this operation. Annotations are never deleted automatically.

## 5. Tests and coverage

| item | result |
|---|---|
| full suite | **1 761 tests** (1 583 at `e6446bc`), 0 failed, 0 skipped, in each of three passes |
| environments | three environments, each created from the hash-locked development set, one pass in each. Each pass ran the files in five parallel pytest processes |
| coverage (pass 1) | statements 9590/9660 = 99.28%; branches 2055/2096 = 98.04% (99.15 % and 97.94 % at `e6446bc`) |
| critical files | 65 files; branches 1984/2012 = 98.61%; lowest 93.45% (`ble/gate.py`, unchanged); none below 92 % |
| new files | `sessions/service.py`, `persistence/sessions.py`, `api/sessions.py`, `services/idempotency.py`, `contracts/session_models.py` and migration 0004: 100 % statements and branches |
| critical files below 100 % branch coverage | `ble/gate.py` 93.45 %; `settings.py` 95.83 %; `ble/compatibility.py` 96.59 %; `gateway/service.py` 97.54 %; `persistence/store.py` 97.74 %; `devices/service.py` 98.61 %; `domain/device_status.py` 98.89 %; `ingestion/service.py` 99.32 % |
| coverage exclusions | one `pragma: no cover` in the new code, on an unreachable re-raise in `api/sessions.py` (`_fail`) |

`devices/service.py` has the same two uncovered branches as before; its percentage changed because covered code moved to
`services/idempotency.py`. No critical file has more uncovered branches than at `e6446bc`.

## 6. Mutation check

**344 of 344** mutants killed: the 264 earlier ones and M265-M344. M257 follows its code to `services/idempotency.py`; no
earlier mutant was removed or weakened. A kill is a test failure; a mutant that does not compile or times out fails the
check. The backend tree was unchanged afterwards. As a control, all 110 distinct test selections of the campaign passed
on the unmutated source, so no kill comes from a test that fails anyway.

The campaign ran in eight parallel processes and killed 343. For M302 the targeted test failed, but pytest ended without
its summary line, which the tool does not accept as a kill; repeated alone, M302 was killed. Two selections of the first
control run had ended the same way after their tests passed. The likely cause is the clean-up of the temporary directory
that parallel pytest processes share (the exception itself was not captured): with a separate directory for each process
the complete control passed.

## 7. Static checks, audits and installation

| check | result |
|---|---|
| ruff check, ruff format --check (`src tests tools`) | clean, 168 files |
| mypy strict (`src tools`) | no issue in 99 files |
| bandit | no finding |
| pip check; pip-audit of the three lock files | no broken requirement, no known vulnerability |
| `export-contracts --check`, `check-config` | no drift; configuration valid |
| runtime-only installation (runtime lock and two wheels, 23 distributions) | 37 of 37 checks of a real `serve` process, with and without storage |
| BLE reference client in its own environment | 5 tests passed; environment unchanged |
| concurrency, cancellation, kill, shutdown, traversal and retention tests, five repetitions of three groups | 15 of 15 runs passed |
| source tree of `software/backend` hashed before, between and after all campaigns | unchanged; afterwards only one label in the benchmark tool was corrected (section 8) and the static, contract and packaging checks were repeated |

## 8. Performance

`tools/session_api_benchmark.py`, two passes with nothing else running. Requests go through the whole application in
process, without a socket. Data sets: small (3 sessions of 120 windows), medium (100 sessions and one of 1 440 windows),
large (400 sessions and one of 17 280 windows, 24 hours at 5 s). 50 warm-up and 200 measured requests per series.
The thresholds were fixed before the first run. *Approved* are the criteria of
[backend-verification-strategy.md](../backend-verification-strategy.md); *proposed* are engineering values.

| threshold | limit | status | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| S1: p95 of every REST operation, default page | 100.0 | approved | 69.3 (large: list_session_status) | 68.2 (large: list_session_status) | yes |
| S2: p95 of every sequential series, any page | 150.0 | approved | 79.3 (large: inferences, 500) | 80.9 (large: inferences, 500) | yes |
| S3: requests answered with another status than expected | 0 | approved | 0 | 0 | yes |
| S4: every emitted window stored once: none lost, repeated or in conflict (ingestion criterion A1) | - | approved | none lost, repeated or in conflict | none lost, repeated or in conflict | yes |
| S5: notification to commit under load, p95 | 1.0 | approved | 0.296 | 0.288 | yes |
| S6: notification to commit under load, maximum | 2.0 | approved | 0.315 | 0.314 | yes |
| S7: increase of that p95 over the unloaded stretch | 0.05 | proposed | 0.012 | 0.003 | yes |
| S8: peak working set of a section | 300.0 | approved | 131.6 | 131.7 | yes |
| S9: p95 of an annotation during ingestion | 100.0 | approved | 33.3 | 29.6 | yes |
| S10: p95 with 4 concurrent readers | 150.0 | proposed | 126.1 | 131.2 | yes |
| S12: process CPU while only ingesting (A5) | 0.1 | approved | 0.027 | 0.018 | yes |
| S13: ingestion queue saturations and overflows (A6) | 0 | approved | 0 | 0 | yes |
| S11: p95 of a full window page, large over medium | 3.0 | proposed | 0.970 | 1.000 | yes |

Large set, sequential requests, milliseconds (pass 1 / pass 2):

| series | p50 | p95 | p99 | max |
|---|---|---|---|---|
| list_sessions | 8.1 / 8.1 | 9.4 / 9.0 | 11.2 / 9.2 | 51.2 / 51.0 |
| get_session | 3.9 / 3.9 | 4.6 / 5.0 | 5.0 / 5.6 | 5.2 / 6.5 |
| list_session_inferences | 12.0 / 11.9 | 57.2 / 59.5 | 61.5 / 62.2 | 67.1 / 62.9 |
| list_session_status | 18.5 / 18.0 | 69.3 / 68.2 | 72.9 / 71.2 | 73.6 / 92.0 |
| list_session_events | 6.6 / 6.7 | 7.6 / 8.1 | 7.8 / 51.5 | 54.1 / 56.3 |
| list_session_gaps | 4.8 / 4.8 | 5.6 / 5.6 | 6.1 / 6.1 | 54.0 / 6.3 |
| list_session_annotations | 4.7 / 4.4 | 11.0 / 7.0 | 12.4 / 8.4 | 12.7 / 9.2 |
| create_session_annotation | 6.0 / 5.9 | 6.9 / 7.3 | 7.6 / 9.0 | 28.7 / 27.3 |
| list_sessions, 500 | 32.0 / 31.2 | 43.0 / 37.2 | 81.0 / 79.0 | 104.6 / 82.7 |
| list_sessions, one device | 8.5 / 8.5 | 10.0 / 10.0 | 15.2 / 15.3 | 17.8 / 17.9 |
| list_sessions, empty (live) | 2.8 / 2.7 | 3.2 / 3.3 | 3.6 / 3.5 | 4.1 / 3.8 |
| inferences, 500 | 27.2 / 26.9 | 79.3 / 80.9 | 84.8 / 84.9 | 89.4 / 86.2 |
| inferences, withheld | 12.1 / 12.2 | 58.1 / 59.7 | 62.1 / 64.1 | 65.6 / 65.8 |
| inferences, not_ready (none) | 3.0 / 3.0 | 4.1 / 3.5 | 4.8 / 3.7 | 4.8 / 3.9 |
| events, kind without a match | 6.8 / 6.7 | 7.9 / 7.5 | 8.3 / 7.8 | 8.6 / 8.1 |
| unknown session | 2.2 / 2.2 | 2.8 / 3.0 | 2.9 / 3.6 | 2.9 / 3.9 |
| inferences, last page | 6.7 / 7.0 | 7.8 / 8.4 | 11.8 / 51.9 | 56.0 / 57.7 |
| list_sessions, last page | 4.7 / 4.6 | 6.4 / 5.3 | 7.0 / 5.9 | 7.7 / 6.1 |
| create_session_annotation, replay | 4.1 / 3.5 | 6.3 / 5.6 | 8.8 / 7.3 | 18.1 / 8.1 |

Concurrent mixed reads on the large set:

| readers | p50 | p95 | p99 | max | requests/s |
|---|---|---|---|---|---|
| 1 | 7.7 / 7.5 | 25.8 / 23.5 | 73.5 / 69.1 | 80.8 / 73.8 | 81.7 / 83.0 |
| 4 | 37.3 / 34.7 | 126.1 / 131.2 | 140.8 / 151.1 | 153.3 / 159.4 | 77.6 / 78.2 |
| 16 | 223.1 / 223.9 | 294.0 / 287.6 | 377.3 / 350.3 | 437.5 / 433.6 | 72.1 / 73.2 |

Ingestion in real time (119 s without, then 119 s with API load; four devices, four clients):

| measure | without load | with load |
|---|---|---|
| windows emitted | 96 / 96 | 96 / 96 |
| windows stored once | 96 / 96 | 96 / 96 |
| records lost or in conflict | 0 / 0 | 0 / 0 |
| notification to commit, p50 (ms) | 265 / 269 | 265 / 264 |
| notification to commit, p95 (ms) | 284 / 285 | 296 / 288 |
| notification to commit, max (ms) | 288 / 288 | 315 / 314 |
| event-loop lag, p95 (ms) | 15.8 / 16.3 | 18.5 / 18.9 |
| process CPU (fraction of one core) | 0.027 / 0.018 | 0.219 / 0.220 |

With load: annotation p95 33.3 / 29.6 ms over 437 / 437 annotations; writer utilisation 0.038 / 0.036; telemetry waited for the writer at most 16.3 / 5.0 ms. Database of the large set: 109 MB for 43,157 records.

How to read these figures:

- S5 to S7 are in seconds, S8 in MB, S12 is a fraction of one core; the other limits are milliseconds or counts.
- The limits of S1 and S2 are the approved REST targets, but the workload is not the one that target names (10 000
  requests of a fixed mix over 30 days of data, analytics included). That measurement is still open.
- S11 was labelled "large over small set" when it was measured, but the tool compares the large with the medium set, where
  a page is equally full. The label was corrected afterwards; the computation, the limit and the results are unchanged.
  Against the small set, whose session has only 120 windows, the ratio for the window list is 5.8 / 6.3, mainly because
  of the tail described next.
- The p95 of full record pages is several times the median (for the status list 69.3 / 68.2 against 18.5 / 18.0 ms).
  Garbage-collection pauses were the probable cause; section 13.6 has the measurement.
- Sixteen concurrent readers have no threshold; their p95 is above 150 ms.
- Four devices give 96 windows for each stretch, so the ingestion percentiles rest on small samples.

## 9. Demonstration

`tools/session_api_demo.py` runs sixteen steps on a loopback Uvicorn server with a simulated transport: enrolment,
device and session creation, history, filters, pages, gaps, annotation, replay, conflict, restricted access, restart and
a search of the log for note text and keys. Exit status 0.

## 10. Defects found and corrected

| found by | defect | correction |
|---|---|---|
| query-plan inspection | a page of gaps sorted all gaps of the session | index on gaps by session, added to `0004_session_history` before its release |
| measurement during design | counting windows when listing took about 160 ms for 50 day-long sessions | coverage totals kept by ingestion and filled in by the migration |
| mutation (M280, M281) | a traversal test never ended when a page repeated its last row | the test helper asserts progress |
| benchmark review | the label of threshold S11 named the wrong data set | label corrected (section 8) |
| full suite | a history test sent its last request after the application had stopped, and failed; its mutant kills were not valid | test corrected; campaign repeated with the control of section 6 |

## 11. Limitations

- Synthetic data on one Windows host. No physical BLE, device, network or power-loss evidence, and no adversarial review.
- `kind` on events reads the remaining events of the session when few match.
- The device operations of the previous release ignore unknown query parameters, which the contract says are refused.
- After a wall-clock correction a later boot can sort before an earlier one in the session list.
- Annotations are not in the change log, so a future feed does not carry them yet. No quota applies (section 4).
- Annotations cannot be changed or deleted singly.

## 12. Reproduction

From `software\backend`, with the environment of its README:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe tools\mutation_check.py
.\.venv\Scripts\python.exe tools\session_api_demo.py
.\.venv\Scripts\python.exe tools\session_api_benchmark.py --out session-bench.json   # with nothing else running
```

The remaining commands (coverage, static checks, audits, contracts) are in the README section "Verify".

## 13. Corrections after the independent source review

An independent review of the 64 files described above asked for corrections. Sections 1 to 12 record the implementation as
it was reviewed; where this section differs, it applies. Section 14 replaces its garbage-collection change. All evidence is again **HOST** evidence with synthetic data.

### 13.1 Findings and results

| finding | result | correction | tests, mutants |
|---|---|---|---|
| A: a cancelled read was no longer accounted for while its worker ran | **confirmed**: on the reviewed source 8 of the 12 tests written for it failed | reads are owned until the worker ends; shutdown is bounded and names what is left; the store is never closed under a snapshot | `test_session_reads.py` (15); M345-M354 |
| B: annotations could use up the store | **confirmed** (documented before as an open decision) | 1 000 per session, 64 MiB charged for all, a reserve for telemetry | `test_annotation_limits.py` (29); M355-M368 |
| C: the refresh procedure of the frontend guide could miss records | **confirmed**: late records, conflicts, most gaps and all annotations leave the totals unchanged that the guide relied on | the guide separates a tail refresh from a reconciliation and states what neither guarantees | `test_session_refresh.py` (11), `test_session_guide.py` |
| D: a mutant without a usable result (M302) | **cause reproduced, attribution inferred** (13.4) | every run isolated; stricter rule for a kill; complete inventory | campaign in 13.4 |
| E: no representative workload | **confirmed**; the first run missed a threshold and exposed a defect (13.6) | `tools/session_workload_benchmark.py`; start-up objects kept from full garbage collections, corrected in section 14 | M378-M380; 13.6 |
| F: coverage totals never compared with a reference | **no discrepancy found** in the implementation | reference computed from the stored records | `test_session_totals.py` (16); M369-M377 |

### 13.2 Reads and shutdown

A cancelled request ends at once; its read stays accounted for until the worker thread has ended, and its failure is
logged without data. `stop` waits within its deadline and reports `session_operations` (a request still runs) and
`session_reads` (a read without a request does). After the writer has stopped, the store refuses new snapshots, interrupts
running statements and waits at most 1 s. If a snapshot is still open the store stays open, `persistence` is reported as
unfinished and the exit status is 1. The instance lock is then held until the process ends.

Not changed: the service of the device operations does not count its own cancelled reads. The store's accounting covers
them at shutdown. Moving that service to the same ownership is recommended as a separate change.

### 13.3 Limits on annotations

| property | kind |
|---|---|
| at most 1 000 annotations in a session | exact, decided in the writer's transaction |
| at most 67 108 864 bytes *charged* for all annotations and the idempotency records of their creation | exact for the charge |
| the pages allocated stay below the charge | **measured** for the cases below, not proven for every sequence of insertions and deletions |
| the size of the file, the write-ahead log, temporary files | not covered by this limit; the limit of the whole store counts the file and its log |
| pages freed by retention | reused by later writes; the file shrinks only when retention runs `VACUUM` |
| the last 1/32 of the database size and free space (64 MiB by default) | refused to annotations, left to telemetry |

Measured on encrypted stores, 2 000 annotations each, bytes per annotation:

| text | allocated | charged | ratio |
|---|---|---|---|
| 1 character | 164 | 402 | 0.41 |
| 80 characters | 250 | 568 | 0.44 |
| 80 characters, with key | 739 | 1592 | 0.46 |
| 500 characters, with key | 1229 | 2474 | 0.50 |
| 251 four-byte characters | 1423 | 2508 | 0.57 |
| 488 four-byte characters (worst ratio) | 4164 | 4499 | 0.93 |
| 500 four-byte characters | 4160 | 4600 | 0.90 |
| 500 four-byte characters, with key | 4647 | 5624 | 0.83 |
| mixed lengths | 895 | 1678 | 0.53 |

With the default limit and the widest annotations, 11 932 were accepted over 12 sessions: charged 67 105 568 bytes, allocated
55 439 360 bytes, write p50 4.35 ms and p95 6.53 ms, write-ahead log at most 4.2 MB. Deleting six of the sessions reduced the
charge to 27 287 200 bytes and the file from 55.7 to 24.9 MB.

A development database created with the earlier, unreleased form of `0004_session_history` lacks the account; adding an
annotation answers 503 there, and the database has to be created again. No released database is affected.

### 13.4 Mutation check

What is measured: pytest removes old temporary directories when it ends. Parallel processes that share one directory
collided there 709 times in 3 326 process ends, a single process never in 507. This project turns warnings into errors, and under
that setting 6 of 123 parallel runs ended with status 1 and without a summary, the signature of M302; with a directory of
their own 0 of 130 did. What is inferred: that M302 ended for this reason. Its error output had not been kept.

Each run now has its own temporary directory. A kill needs exit status 1, a failed test in the report and the summary line;
anything else is invalid and fails the check. M1-M344 are kept; M336-M338 follow the code they change. M345-M380 are new.

| run | result |
|---|---|
| control: every distinct test selection on the unmutated source | 125/125 selections pass on the unmutated source; working tree unchanged: True (290 files hashed) |
| full campaign, one run, 8 parallel jobs | 380/380 mutants killed; working tree unchanged: True (290 files hashed) |

### 13.5 Verification of the corrected source

| item | result |
|---|---|
| full suite | **1 834 tests**, 0 failed, 0 skipped, in each of three passes in three newly created hash-locked environments (eight parallel pytest processes each) |
| coverage (pass 1) | statements 9754/9824 = 99.29%; branches 2095/2136 = 98.08% |
| critical files | 66 files; branches 2024/2052 = 98.64%; lowest 93.45% (`ble/gate.py`); none below 92 % |
| below 100 % branch coverage | `ble/gate.py` 93.45 %; `settings.py` 95.83 %; `ble/compatibility.py` 96.59 %; `gateway/service.py` 97.54 %; `persistence/store.py` 97.79 %; `devices/service.py` 98.61 %; `domain/device_status.py` 98.89 %; `ingestion/service.py` 99.32 % |
| ruff check, ruff format --check, mypy strict, bandit | clean |
| pip check; pip-audit of the three lock files | no broken requirement, no known vulnerability |
| `export-contracts --check`, `check-config` | no drift; configuration valid |
| runtime-only installation, checks of a real `serve` process | {"all_ok": true, "n": 37} |
| loopback demonstrations (sessions, devices) | exit status 0 |
| BLE reference client in its own environment | 5 tests passed; environment unchanged |
| concurrency, cancellation, kill, shutdown, restore and retention tests, five repetitions of three groups | 15 of 15 runs passed |
| source tree of `software/backend` hashed before, between and after all campaigns | unchanged |

**Standby.** The laptop entered Modern Standby during a part of these checks (Windows event log, 23 Dec 2026, UTC):

| evidence | time | standby |
|---|---|---|
| suite pass 1 | about 21:33:55-21:50:50 | 21:31:27-21:49:11, about 15 of its 17 minutes |
| suite pass 2 | about 21:50:55-21:54:35 | none |
| suite pass 3 | about 21:54:35-21:58:09 | from 21:57:32, its end |
| static checks, audits, installation, demonstrations, BLE client tests | 21:58:09-22:00:01 | 21:57:32-22:06:55, all of it |
| repeated runs | 22:00:09-22:02:48 | the same period, all of it |
| mutation control and campaign, benchmarks, readers | 24 Dec, 05:50:21-07:16:15 | none; mains power, no power event |

The processes went on during standby and every check ended with status 0. These are results about function; their run times
say nothing. Only the last row is evidence about time. Section 14 repeats all of it without standby.

An earlier attempt at these passes had one failure in 1 831 tests: the helper `emit` of the device tests took the commit of
the session start for the commit of its own windows when the writer was slow. The interleaving was reproduced (the old helper
failed, the corrected one passed) and the helper now waits for the records it produced. The passes were then repeated in
full. A later control run failed for one selection because the tool did not copy the contract files its test reads; the tool
now does. Another control and campaign were stopped by the laptop's sleep (selections and mutants exceeded 300 s) and repeated
from the control, without a timeout. Two selections need 228 and 252 s even undisturbed, close to that limit, so a slower host
could exceed it. `test_gateway.py` read through a closed store in one test and now opens it again; reading a closed store is refused.

### 13.6 Performance

**A first series missed two thresholds.** Workload: p95 of the status list 143.4 ms and of the window pages 123.5 ms (limit
100). Standard benchmark: the telemetry p95 rose by 57 ms in pass 1 (limit 50) and by 36 ms in pass 2. The laptop had lost
mains power four minutes after the start, and Windows logged a standby during the standard benchmark, so those two passes are
not reliable; the workload was not in standby. Compared alternately on battery, reviewed and corrected source were
equally fast.

The slow answers had a cause in the application as well, also present in the reviewed source: a full collection of CPython's garbage
collector stops every thread while it visits all objects, most of them created by the start-up. With one request every 0.2 s
on battery:

| source | window page p95 | status page p95 | longest full collection |
|---|---|---|---|
| reviewed | 109-110 ms | 128-137 ms | 190 ms |
| corrected, before this change | 106-110 ms | 126-138 ms | 152 ms |
| corrected, start-up objects frozen | 27-29 ms | 40-43 ms | 3 ms |

Two runs per row, the last row three. The laptop was on battery. The runs carry no times of their own, and two standby
periods of 28 s (21:13:56 and 21:22:22 UTC, 23 Dec) lie close to them, so an overlap cannot be excluded. The order was alternating, the
length of the collections was measured directly, and the difference appeared in every pair. This supports, for the paced
history pages, that full collections caused most of the tail. It does not show how much of the two missed thresholds was
due to the collector, to the battery or to standby; that was not separated.

The application was changed to exclude from collection what exists once it has started (`gc.freeze`) and to release it when
it stops. Section 14 describes the final form of this change.

The following results are from the source of this section, on mains power with a keep-awake request; power state and Windows' sleep
events were recorded and show no interruption.

**Standard benchmark**, two passes, nothing else started by the tests running, thresholds unchanged:

| threshold | limit | status | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| S1: p95 of every REST operation, default page | 100.0 | approved | 23.3 (`list_session_status`) | 21.9 (`list_session_status`) | yes |
| S2: p95 of every sequential series, any page | 150.0 | approved | 50.9 (`list_sessions, 500`) | 47.4 (`list_sessions, 500`) | yes |
| S3: requests answered with another status than expected | 0 | approved | 0 | 0 | yes |
| S4: every emitted window stored once: none lost, repeated or in conflict (ingestion criterion A1) | - | approved | none lost, repeated or in conflict | none lost, repeated or in conflict | yes |
| S5: notification to commit under load, p95 | 1.0 | approved | 0.287 | 0.295 | yes |
| S6: notification to commit under load, maximum | 2.0 | approved | 0.314 | 0.303 | yes |
| S7: increase of that p95 over the unloaded stretch | 0.05 | proposed | 0.005 | -0.007 | yes |
| S8: peak working set of a section | 300.0 | approved | 130.1 | 129.7 | yes |
| S9: p95 of an annotation during ingestion | 100.0 | approved | 35.1 | 36.2 | yes |
| S10: p95 with 4 concurrent readers | 150.0 | proposed | 116.6 | 87.6 | yes |
| S12: process CPU while only ingesting (A5) | 0.1 | approved | 0.009 | 0.023 | yes |
| S13: ingestion queue saturations and overflows (A6) | 0 | approved | 0 | 0 | yes |
| S11: p95 of a full window page, large over medium | 3.0 | proposed | 1.030 | 1.010 | yes |

| readers (large set), pass 1 / pass 2 | p50 | p95 | p99 | max | requests/s |
|---|---|---|---|---|---|
| 1 | 9.1 / 10.4 | 28.3 / 29.7 | 31.8 / 32.5 | 39.5 / 36.0 | 81.3 / 74.7 |
| 4 | 51.8 / 41.2 | 116.6 / 87.6 | 136.8 / 99.1 | 191.8 / 160.6 | 70.0 / 85.9 |
| 16 | 213.4 / 210.1 | 272.9 / 274.0 | 314.3 / 293.4 | 401.6 / 366.0 | 75.4 / 76.7 |

**Representative workload.** `tools/session_workload_benchmark.py`: 30 days of synthetic history of one device (one 24-hour
session a day, a window every 5 s; 30 sessions, 527 160 records, of them 509 760 windows; 1286 MB), four further synthetic devices streaming in real time, production
rate limits, one minute of warm-up, then 10 000 requests at 5 per second. The mix is 60 % live snapshots, 20 % pages of
200 windows, 10 % session details and 10 % others (session list 2, status 2, events, gaps, annotation list, new annotation,
device list and feature list 1 each). It is **not** the approved benchmark that also contains session analytics: those
operations do not exist yet, and that measurement stays open.

| threshold | limit | status | measured | met |
|---|---|---|---|---|
| W1: p95 of every operation | 100.0 | approved | 60.0 (`list_session_status`) | yes |
| W2: answers with another status than expected | 0 | approved | 0 | yes |
| W3: completed requests per second, of the target | 0.99 | proposed | 1.000 | yes |
| W4: every emitted window stored once | - | approved | none lost, repeated or in conflict | yes |
| W5: notification to commit during the requests, p95 | 1.0 | approved | 0.288 | yes |
| W6: notification to commit, maximum | 2.0 | approved | 0.396 | yes |
| W7: increase of that p95 over the baseline | 0.05 | proposed | 0.002 | yes |
| W8: peak working set | 300.0 | approved | 117.5 | yes |
| W9: p95 with 4 concurrent readers | 150.0 | proposed | 117.4 | yes |

| operation (milliseconds) | requests | p50 | p95 | p99 | max | unexpected |
|---|---|---|---|---|---|---|
| get_device_live | 6000 | 5.6 | 8.4 | 9.9 | 22.9 | 0 |
| list_session_inferences | 2000 | 19.0 | 28.6 | 35.7 | 81.9 | 0 |
| get_session | 1000 | 6.7 | 9.6 | 11.0 | 14.8 | 0 |
| list_sessions | 200 | 16.0 | 22.3 | 28.3 | 39.7 | 0 |
| list_session_status | 200 | 26.8 | 60.0 | 73.9 | 80.4 | 0 |
| list_session_events | 100 | 14.2 | 37.4 | 50.9 | 144.1 | 0 |
| list_session_gaps | 100 | 8.6 | 17.0 | 17.7 | 18.7 | 0 |
| list_session_annotations | 100 | 5.6 | 8.6 | 9.3 | 12.0 | 0 |
| create_session_annotation | 100 | 13.9 | 18.5 | 33.0 | 50.4 | 0 |
| list_devices | 100 | 6.9 | 8.8 | 10.7 | 10.8 | 0 |
| list_feature_availability | 100 | 3.0 | 3.6 | 3.9 | 4.3 | 0 |
| **all** | 10000 | 6.3 | 24.7 | 32.6 | 144.1 | 0 |

Achieved 5.00 requests/s over 2000 s; at most 1 in flight; 12 credential renewals; the sender was late by p95 22.6 ms. Telemetry: 240 windows without requests and 1648 with them, each stored once; notification to commit p50 / p95 / max 265 / 285 / 306 ms without and 268 / 288 / 396 ms with requests. Writer utilisation 0.013; telemetry waited for the writer at most 0.4 ms. The database grew from 1286.2 to 1300.7 MB; peak working set 118 MB.

Concurrent readers on this store after the workload: 1: p95 28 ms, 76 requests/s; 4: p95 117 ms, 66 requests/s; 16: p95 345 ms, 65 requests/s.

**Concurrent readers**, 30-day store, a 24-hour session, no pauses, means of four repetitions (no threshold is set for more
than four readers):

| case | requests/s | p50 ms | p95 ms | process CPU (cores) | wait for a worker | wait for a connection | SQL calls | worker CPU |
|---|---|---|---|---|---|---|---|---|
| 1 | 92 | 9 | 24 | 0.99 | 0.1 | 0.1 | 0.2 | 7.9 |
| 2 | 94 | 22 | 39 | 1.10 | 0.2 | 0.1 | 1.3 | 9.0 |
| 4 | 85 | 43 | 87 | 1.31 | 0.4 | 0.4 | 2.2 | 12.6 |
| 8 | 72 | 111 | 178 | 1.34 | 0.7 | 27.5 | 4.0 | 14.4 |
| 16 | 71 | 225 | 307 | 1.40 | 0.9 | 129.5 | 4.0 | 15.2 |
| 32 | 74 | 417 | 575 | 1.37 | 166.8 | 155.4 | 3.8 | 14.5 |
| 1 without cyclic gc | 99 | 8 | 20 | 1.00 | 0.1 | 0.1 | 0.2 | 7.2 |
| 4 without cyclic gc | 87 | 40 | 84 | 1.34 | 0.4 | 0.4 | 2.2 | 12.5 |
| 16 without cyclic gc | 75 | 214 | 291 | 1.44 | 0.8 | 121.0 | 3.4 | 14.6 |
| 16 pool 16 | 74 | 203 | 398 | 1.50 | 3.5 | 2.2 | 7.6 | 16.8 |
| 16 four workers | 71 | 222 | 302 | 1.39 | 134.4 | 0.5 | 2.7 | 15.0 |

Times are milliseconds per request, averaged. Throughput does not grow with the number of readers, while the process uses
1.0 to 1.5 cores: building and validating a page is Python code, of which one thread runs at a time. SQLite calls take 0.2 to
8 ms. From eight readers on, requests also wait for one of the four pooled connections, but a pool of 16 or only four
worker threads moves the waiting elsewhere and leaves the throughput unchanged. Sixteen readers without pauses are therefore a
saturated process, not a slow query. No change was made for them: no requirement names such a load, and the remedy would be
less work per record or more processes.

### 13.7 Known differences and limitations

- All thirteen device operations and all eight authentication operations ignore unknown query parameters, although the
  contract says they are refused; the eight session operations refuse them. Only `list_devices` has query parameters, so
  only there does a misspelt one change the answer (first page, default size). Recommended as a separate, announced change.
- The store of the workload takes 1.29 GB for 30 days of one device. Continued at that rate, the default limit of 2 GiB would
  be reached after about 50 days unless retention removes older sessions. This is an estimate from synthetic data: one window
  is left out every five minutes (509 760 stored of 518 400, 8 640 missing) and the device reconnects three times a day
  (90 reconnections). Another pattern of losses, events and reconnections gives another size.
- The figures come from one laptop on mains power. In the first run of the workload, on battery and before the change to
  the garbage collection, the medians were 1.4 to 2.1 times as high; a threshold met here may be missed on battery.
- Creating an annotation writes no change-log entry, so the planned change feed would not announce it.
- The storage limit is shared by all clients: one client can use it up for the others.
- Not verified here: physical BLE, power loss, TLS, adversarial testing, analytics, synchronisation, the real-time stream.

### 13.8 Reproduction

```powershell
.\.venv\Scripts\python.exe tools\mutation_check.py --control --jobs 8
.\.venv\Scripts\python.exe tools\mutation_check.py --jobs 8 --json mutation.json
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --data DIR
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --data DIR --out workload.json   # with nothing else running
```

## 14. Ownership of the garbage collector (24 Dec 2026)

A second review found that the change of section 13.6 treated state of the whole interpreter as the application's own.
This section replaces that change. The API, the schema and the stored data are not affected.

### 14.1 Observations on CPython 3.11.6

Each observation in an interpreter of its own, with the application of section 13:

| observation | section 13 | now, ordinary application | now, dedicated process |
|---|---|---|---|
| objects frozen before the start / after the stop | 124 963 / **0** | 124 997 / 124 978 | 125 004 / 124 985 |
| two applications, frozen after the inner one stopped | **0** | 0, never any | 134 103 of 134 130 |
| collection switched off by the caller | a full collection was **forced** | none | none |
| a cycle that existed at the start and was dropped while running | kept until the stop | freed | kept until the stop |

The small differences are frozen objects that were freed by their reference counts. The last row is a consequence of
freezing a whole generation, not a leak: the cycle is freed after the stop.

### 14.2 Correction

`create_app` no longer touches the collector. `create_app(dedicated_process=True)`, which `serve` passes, claims the permanent
generation after the start and releases it when the application has stopped (`collector.py`; rules and limits in
[backend-architecture.md](../backend-architecture.md)). The claim is refused, without any change, if another application holds
it, if objects are frozen already or if automatic collection is off. The benchmarks use the same parameter and stop if
nothing is frozen, so they measure the configuration of `serve`.

### 14.3 Tests and mutants

`test_app_lifecycle.py` has 22 tests in place of one; each runs its scenario in a separate interpreter and asks the
collector about particular objects instead of comparing counts. The former fixture released all frozen objects and switched
collection on, so it could not have shown that a caller's state is kept.

Run against the behaviour of section 13 behind the new interface, 14 of the 22 fail:

| scenarios | why |
|---|---|
| objects frozen before (2), collection switched off (2), objects frozen by somebody else meanwhile, a refused application | the caller's generation is extended and released, a collection is forced |
| ordinary application alone, inside a dedicated one; dedicated inside dedicated; first of two stops first | every application freezes, and the first to stop releases for all |
| shutdown that fails, cancelled while stopping | the objects were released before the shutdown, now after it: a changed rule, not a former defect |
| simultaneous claims, second claim by the holder | the new rule of one holder; there was none before |

The other 8 pass on both: thresholds, the release after a stop, automatic collection of later garbage, repetition, a failed start,
an exception, cancellation while running, and the real `serve`.

M1-M377 are unchanged. M378-M380 keep their meaning and follow the code to `collector.py`. M381-M391 are new: an ordinary
application that freezes, `serve` without the parameter, each of the three refusals, the right that is not returned or is
given away by another, release before the shutdown, no release after a cancellation, release of what others froze.

**Repeated starts.** 40 starts and stops with an encrypted store, 20 000 dropped cycles in each. Objects tracked after a full
collection: 119 291 after the first and after every later round, with and without the optimisation; every application was
freed. Allocated blocks: 418 243 to 419 131, and 418 259 to 419 118 without the optimisation (the measurement stores its own results).
Private memory of the process, which includes what the allocator keeps: 70.9 MB throughout, and 68.7 to 70.7 MB without.

### 14.4 Verification

One supervised run on 24 Dec 2026, 07:56:32-09:46:51 UTC, on mains power with a temporary keep-awake request. Each stage
had to succeed before the next. No power change, standby or sleep was recorded in any stage. The source tree was the same
before and after (SHA-256 `9829adf7…`).

| item | result |
|---|---|
| lifecycle and `serve` tests, five repetitions | 42 of 42 passed in each |
| full suite in three new hash-locked environments | **1 855 tests**, 0 failed, 0 skipped, in each |
| coverage (pass 1) | statements 9806/9876 = 99.29 %; branches 2107/2148 = 98.09 % |
| critical files (`app.py` and `collector.py` added) | 68 files; lowest 93.45 % (`ble/gate.py`); `app.py`, `collector.py`, `__main__.py` 100 % |
| ruff, format, mypy strict, bandit, pip check, three audits, contracts, configuration | exit status 0 |
| runtime-only installation; two demonstrations; BLE reference client | 37 of 37 checks; exit status 0; 5 tests, environment unchanged |
| repeated concurrency and recovery runs | 15 of 15 |
| mutation control; campaign | 136 of 136 selections; **391 of 391** killed |
| 30-day store of section 13, reused | integrity, schema and row counts confirmed; not regenerated |

Two control selections took 241 and 270 s of the limit of 300 s; a slower host could exceed it.

### 14.5 Performance

Thresholds unchanged, all met. Section 13 and this section are single series on one laptop; differences between them are
within what the passes of one series differ among themselves, so they show no loss and prove no gain.

| standard benchmark, pass 1 / pass 2 | limit | section 13 | now |
|---|---|---|---|
| S1: p95 of every operation, default page (ms) | 100 | 23.3 / 21.9 | 38.9 / 20.5 |
| S2: p95 of every series (ms) | 150 | 50.9 / 47.4 | 58.5 / 36.2 |
| S5: notification to commit, p95 (s) | 1.0 | 0.287 / 0.295 | 0.291 / 0.295 |
| S7: increase of that p95 (s) | 0.05 | 0.005 / -0.007 | 0.003 / 0.000 |
| S8: peak working set (MB) | 300 | 130.1 / 129.7 | 131.9 / 132.9 |
| S9: p95 of an annotation during ingestion (ms) | 100 | 35.1 / 36.2 | 33.5 / 34.8 |
| S10: p95 with 4 readers (ms) | 150 | 116.6 / 87.6 | **148.5** / 81.7 |
| 16 readers, p95 (ms), no limit set | - | 272.9 / 274.0 | 269.0 / 272.0 |

S10 met its (proposed) limit in pass 1 by 1.5 ms only. That pass was slower as a whole: the median of the status list was 29 ms
against 18 ms in pass 2, with the same source. The cause was not determined.

| 30-day workload, 10 000 requests at 5 per second | limit | section 13 | now |
|---|---|---|---|
| W1: highest p95 of an operation (ms) | 100 | 60.0 | 53.2 |
| all requests, p50 / p95 / p99 (ms) | - | 6.3 / 24.7 / 32.6 | 6.4 / 24.4 / 29.9 |
| all requests, maximum (ms) | - | 144.1 | **563.7** |
| W2: unexpected answers | 0 | 0 | 0 |
| W4: telemetry windows stored once | all | 240 + 1 648 | 240 + 1 648 |
| W6: notification to commit, maximum (s) | 2.0 | 0.396 | 0.318 |
| W7: increase of the p95 of the commit (s) | 0.05 | 0.002 | -0.001 |
| W8: peak working set (MB) | 300 | 117.5 | 125.7 |
| W9: p95 with 4 readers (ms) | 150 | 117.4 | 79.4 |

One window page took 563.7 ms. The event loop was never late by more than 35 ms in that time, so it was not a pause of the whole
process, as a full collection would be; the cause was not determined.

| readers, no pauses | section 13: requests/s, p95 (ms) | now |
|---|---|---|
| 1 | 92, 24 | 103, 19 |
| 4 | 85, 87 | 94, 84 |
| 8 | 72, 178 | 91, 134 |
| 16 | 71, 307 | 85, 250 |
| 32 | 74, 575 | 84, 464 |
| 16, pool of 16 connections | 74, 398 | 85, 340 |
| 16, four worker threads | 71, 302 | 83, 268 |
| 16, cyclic collection off | 75, 291 | 87, 244 |

The conclusion of section 13.6 holds: the throughput does not grow with the readers, at 1.0 to 1.6 cores.
