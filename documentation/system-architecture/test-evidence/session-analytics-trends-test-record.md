# Session analytics and historical trends: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-24 and 2026-12-25 |
| branch, base | `feature/session-analytics-trends-api`, from `main` at `bbe7c49` (the work is uncommitted, so HEAD is still that commit) |
| host | Windows 11 Home 10.0.26300; AMD64 (12 logical CPUs), mains power |
| backend environment | CPython 3.11.6; dependencies and lock files unchanged from `bbe7c49` |
| evidence class | **HOST** only: synthetic records, simulated transports, synthetic application clients in process and over loopback, temporary encrypted stores, **a synthetic consent handed to the application in code**. No radio, device, participant recording or research data set |
| scope | `get_session_analytics` and `get_trends`, schema revision `0005_session_analytics`; corrected after an independent review of the source on 25 Dec 2026 (section 8). Sections 4 to 6 are the results of the corrected source |
| source verified | `software/backend`, SHA-256 over the sorted list of file hashes `216b8b25305ff4066c2bff29690393430d05797f7e970e8c760516fa6b318308`, the same before and after every stage up to section 6.3. The interference benchmark and the fragmented stores of section 8 were measured with `01342fba8545bc953977685d3aaad839efbd731e35ee852454f9d7bd525441e0`, which differs in one file, that benchmark itself (section 8.7) |

Nothing here is clinical, hardware, network or production evidence. No separate adversarial security review was made.

**An application started with `serve` refuses both operations with 403 `consent_required`.** This release has no consent
record and no operation that creates one. Everything below that shows an answer was obtained with an injected consent.

## 1. What was built

| requirement | realisation | main tests |
|---|---|---|
| summary with coverage and denominators | `analytics/service.py`, `analytics/rules.py`; `coverage` is that of `get_session` | `test_session_analytics.py`, `test_analytics_rules.py` |
| alert episodes that never bridge a withheld, not ready or missing window, a session or a boot | runs of consecutive device sequence numbers | the same, `test_analytics_oracle.py` |
| trends in UTC hours or days, at most 366 buckets | `persistence/analytics.py`: whole hours from the hour counts, cut ends from an index; limit decided in `api/analytics.py` before any read | `test_trends.py` |
| no recomputation of the model's decisions | the device's inference state and smoothed alert are counted; no score is read | `test_analytics_rules.py`, mutants M419, M420, M439, M440 |
| consent, fail closed | `analytics/consent.py`, asked before the read and before the answer | `test_analytics_consent.py` |
| object access | the session is resolved as in every session operation; a trend of an inaccessible device equals that of an unknown one | `test_analytics_consent.py`, `test_trends.py` |
| bounded work | at most 20,000 episodes or a refusal, one summary at a time, an abandoned summary stops | `test_analytics_bounds.py` |
| one origin for each trend | `origin`, authorised and queried as asked | `test_trends.py`, `test_analytics_oracle.py` |
| no stored answer | table `window_hours` with the windows of a session by hour, kept by a trigger in the statement that stores a window, and two partial indexes; every answer is computed on request | `test_analytics_persistence.py`, `test_analytics_oracle.py` |
| ownership of reads, bounded shutdown | the read path of the session service | `test_analytics_lifecycle.py` |

The rules are specified in [application-api-contract.md](../application-api-contract.md) section 1.4 and the choices in
[backend-architecture-decisions.md](../backend-architecture-decisions.md). Paths, scopes and operation
identifiers are unchanged; the published contract gained an optional parameter, a value and an error code (section 8.6). 31 operations are served and 19 planned, 50 in all; the health endpoints are not counted.

## 2. Independent calculation

`test_analytics_oracle.py` keeps a ledger of what the simulated devices sent and derives the expected answers from it. It
uses neither SQL nor production code. The histories come from 24 seeds and mix devices, boots, origins, losses, late,
repeated and conflicting deliveries, reconnections, clock steps, withheld and not ready windows, windows whose own
decision differs from the smoothed one, and calibrations. Further histories are fragmented (every other window lost,
alternating decisions) or follow the frozen 4-of-5 smoothing, and three origins of one device overlap in time. After each history the stored hour counts must equal a full
recount. A
separate test proves that every one of these cases occurs in them, so that a generator that produces only simple
histories fails. Further tests compare long sessions of one kind, show that the order of arrival changes no count, and
add up buckets of any size to the session's total.

The examples of the [frontend guide](../frontend-analytics-integration.md) are answers of the application to a short
history that was also worked out by hand; a test keeps them equal and valid against the published schemas.

## 3. Defects found while developing

| found by | defect | correction |
|---|---|---|
| review against the boot reuse rules | whether a later window existed was read from the state of the boot, which changes when a device uses a boot identifier again: the end of an episode of a finished session could change | only records of the session itself are used, and they never change; `test_the_end_of_an_episode_stays_what_it_was_when_the_boot_identifier_is_used_again` |
| query plan test | an index hint was dropped without a message, and the positive windows were read through the payloads of all valid ones | expressed in the order clause; the plan is tested |
| mutation check | M452 survived: the consent test did not show that nothing had been read | the test now fails on any read before consent |
| complete suite | a test listed the indexes of the schema without the new ones | the list names them |
| first workload pass | **an approved threshold was missed**: `get_trends` p95 205 ms, limit 150 ms. 30 days have 509,880 windows, and the trend read the index entry of each; that index does not fit into the page cache | the windows are counted by hour when they are stored; the threshold was not changed (section 6) |
| review of the tests during that change | no test had a range cut inside an hour, and none could tell the smoothed decision from that of the single window | tests and mutants M467-M480 added |
| complete suite | a backup copy damaged in its first page or in a page of the schema was not reported as `backup_verification_failed`: another exception escaped and the partial copy stayed. The defect is older than this work; the larger schema made a test meet it | `verify_database_file` reports it; the test damages every page in turn; M481 |
| mutation control | two older tests looked for the texts `0.73` and `1.25` in a log, which a time stamp can contain | values that no time contains |
| implausible result | the benchmark of the commit time stored nothing, because its batch identifiers were already in the history | every timed batch must be stored, or the benchmark fails; the earlier figures were discarded |

Defects of the test tools (a wrong counter name, a store left open, a limit test that depended on the speed of the
computer, a benchmark that divided by zero for very short runs) were corrected before the source was frozen.

## 4. Automated verification

| check | result |
|---|---|
| complete suite, three fresh environments installed from the locked files with hashes | 3 x 2,258 tests passed, none skipped; warnings are errors |
| coverage of the first of them | statements 10396/10458 = 99.41%; branches 2225/2260 = 98.45%; critical files: 80 (64 with branches), each at least 92 % of its branches; lowest: `ble/gate.py` 93.45% |
| concurrency, cancellation, consent, start and shutdown tests, 15 repetitions in 4 groups | 60 of 60 runs passed |
| `ruff check`, `ruff format --check` | All checks passed!; 202 files already formatted |
| `mypy` strict | Success: no issues found in 113 source files |
| `bandit` | no issue |
| `pip check`, `pip-audit` of the runtime, development and BLE lock files | no broken requirement, no known vulnerability |
| `export-contracts --check`, `check-config` | passed |
| installation of the runtime dependencies alone, from built wheels | 43 of 43 checks passed |
| demonstrations: authentication, devices, sessions, analytics | passed |
| BLE reference client in its own environment | Ran 5 tests, passed; environment unchanged |
| device and session benchmarks whose support code changed | both run to the end; no measurement is taken from them |

## 5. Mutation check

| step | result |
|---|---|
| control: every distinct test selection on the unmodified source | 221/221 pass; slowest 256 s |
| mutants | 510/510 killed by a failing test; working tree unchanged |

M1 to M416 keep their meaning. M417 to M480 concern this work: null shares and denominators, episode boundaries, bucket
bounds and alignment, conflicts, origins, consent, access, ownership of the read, disclosure, stale or
incomplete hour counts, cut ends and the migrated schema. M481 concerns the verification of a backup copy. M482 to M510 concern
the corrections of section 8. The texts that six earlier mutants replace had moved and were found again with the same
meaning; one names a test that was renamed.

Each run is stopped after 300 s, which counts as a failure of the check. The slowest control selection, two complete files
of storage tests used by one mutant, came close to that limit with five parallel processes, so the control runs with three.

## 6. Performance

The thresholds were written down before the first measurement. **Approved** ones come from
[backend-verification-strategy.md](../backend-verification-strategy.md) section 2; **proposed** ones are values of this
work that nobody has approved. Measurements ran one after another with nothing else running, on mains power.

**Every approved limit is met.** Every proposed limit of the workload and of the analytics benchmark is met as well, also that for the summary of 30 unbroken
days, which the reviewed source missed.

The interference benchmark of section 8.4 is a heavier load. There every approved limit is met too, but one proposed limit is
**missed**: summary of 20,000 episodes in `fragmented`, p95, 4.0 s against 3.0 s.

Two workload passes of the source before the review are not counted. One, with the earlier source, missed the approved limit of a route (section 3). In
another, mains power was lost; it met every limit, but the criterion requires mains power, so it was made again.

### 6.1 Request workload of the REST criterion

30 days of one device (527,370 records), one simulated device streaming, 5 requests per second, one minute of warm-up,
10,000 measured requests per pass: 60 % live snapshots, 20 % pages of 200 windows, 10 % analytics of a 24-hour session,
2 % trends (half of them with ends inside an hour) and 8 % others. The application is served by uvicorn on a loopback socket.

| operation (requests per pass) | server p50, ms | server p95, ms | server p99, ms | client p95, ms |
|---|---|---|---|---|
| `get_device_live` (6,000) | 4.2 / 4.2 | 5.6 / 5.9 | 17.9 / 18.1 | 7.6 / 7.9 |
| `list_session_inferences` (2,000) | 15.6 / 15.8 | 24.0 / 25.7 | 30.7 / 32.2 | 29.5 / 29.5 |
| `get_session_analytics` (1,000) | 28.0 / 28.3 | 38.9 / 39.7 | 47.3 / 48.8 | 40.7 / 41.5 |
| `get_trends` (200) | 14.4 / 14.6 | 24.5 / 26.1 | 30.1 / 32.1 | 26.0 / 27.6 |
| `get_session` (100) | 4.6 / 4.6 | 5.8 / 5.6 | 17.6 / 18.5 | 7.8 / 7.8 |
| `list_sessions` (100) | 13.5 / 13.5 | 18.3 / 18.8 | 26.4 / 24.6 | 20.2 / 20.4 |
| `list_session_status` (100) | 23.5 / 24.2 | 32.1 / 33.5 | 38.6 / 38.2 | 35.7 / 38.9 |
| `list_session_events` (100) | 11.8 / 12.0 | 22.3 / 21.8 | 24.4 / 24.1 | 24.1 / 23.5 |
| `list_session_gaps` (100) | 6.2 / 6.1 | 8.7 / 9.4 | 19.3 / 19.8 | 11.5 / 11.4 |
| `list_session_annotations` (100) | 3.6 / 3.6 | 4.5 / 5.1 | 9.5 / 9.7 | 6.4 / 7.1 |
| `create_session_annotation` (100) | 14.3 / 14.3 | 35.3 / 21.5 | 36.2 / 23.5 | 37.3 / 24.0 |
| `list_devices` (100) | 5.2 / 5.2 | 6.8 / 8.3 | 18.8 / 18.6 | 8.6 / 11.1 |
| **all** (10,000) | 4.7 / 4.7 | 28.5 / 28.6 | 35.9 / 37.4 | 30.6 / 30.9 |

Two figures: first and second pass, each in a new process on a new copy of the database.

| criterion | status | limit | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| p95 of all requests, server side | approved | ≤ 100 | 28.46 | 28.64 | yes |
| analytics answers without valid windows | approved | ≤ 0 | 0 | 0 | yes |
| working set of the last five minutes over that of the first five after the warm-up | proposed | ≤ 0.1 | -0.3135 | -0.3451 | yes |
| p95 of every operation, server side | approved | ≤ 150 | 38.9 (`get_session_analytics`) | 39.7 (`get_session_analytics`) | yes |
| p95 of all requests, as the client sees it | approved | ≤ 100 | 30.63 | 30.88 | yes |
| answers with another status than expected | approved | ≤ 0 | 0 | 0 | yes |
| completed requests per second, of the target | proposed | ≥ 0.99 | 1 | 1 | yes |
| every emitted window stored once | approved | all | 60 windows, 60 distinct, 0 conflicts, 0 lost; 412 windows, 412 distinct, 0 conflicts, 0 lost | 60 windows, 60 distinct, 0 conflicts, 0 lost; 412 windows, 412 distinct, 0 conflicts, 0 lost | yes |
| notification to commit during the requests, p95 | approved | ≤ 1 | 0.2954 | 0.2961 | yes |
| notification to commit, maximum | approved | ≤ 2 | 0.33 | 0.309 | yes |
| increase of that p95 over the baseline | proposed | ≤ 0.05 | 0.0082 | 0.0104 | yes |
| peak working set | approved | ≤ 300 | 128 | 130.3 | yes |
| p95 with 4 concurrent readers | proposed | ≤ 150 | 111.9 | 94.31 | yes |

Mixed reads by several clients at once, client p95 in ms: 1 reader 26.5 / 30.2; 4 readers 112 / 94.3; 16 readers 284 / 286. No request failed. No limit is set for 16 readers.

Neither pass reported an error of a connection. The message that earlier passes logged is explained in section 8.5.

### 6.2 The operations alone, with readers and with ingestion

| criterion | status | limit | pass 1 | pass 2 | met |
|---|---|---|---|---|---|
| summary of a 24-hour session | proposed | ≤ 100 | 38.34 | 46.72 | yes |
| summary of a 30-day session | proposed | ≤ 1000 | 781.1 | 683.4 | yes |
| 7 days by the hour, 30 days by the day | proposed | ≤ 150 | 30.48 | 18.2 | yes |
| 366 hours, 366 days | proposed | ≤ 200 | 43.67 | 42.86 | yes |
| ranges and devices without records | proposed | ≤ 25 | 5.945 | 9.271 | yes |
| failed requests, in every section | proposed | ≤ 0 | 0 | 0 | yes |
| working set after 1,000 summaries | proposed | ≤ 0.1 | 0.0013 | 0.0005 | yes |
| commit p95 with revision 0005 over without | proposed | ≤ 1.1 | 1.028 | 1.088 | yes |
| size of what revision 0005 added over that of the store | proposed | ≤ 0.05 | 0.0232 | 0.0232 | yes |
| every window emitted during the reads stored once | approved | all | 12 windows, 12 distinct, 0 conflicts, 0 lost | 12 windows, 12 distinct, 0 conflicts, 0 lost | yes |

| request, one reader, client side | p50, ms | p95, ms | max, ms |
|---|---|---|---|
| session 24 h, first | 27.0 / 26.8 | 38.9 / 36.2 | 53.1 / 54.8 |
| session 24 h | 17.3 / 16.9 | 21.7 / 18.2 | 27.7 / 20.1 |
| trend 7 days hourly | 15.1 / 13.2 | 16.2 / 14.7 | 18.3 / 19.0 |
| trend 30 days daily | 9.6 / 8.3 | 10.9 / 9.2 | 14.6 / 10.7 |
| trend 7 days hourly, cut ends | 19.3 / 16.3 | 30.5 / 18.2 | 33.0 / 23.2 |
| trend 30 days daily, cut ends | 13.6 / 11.7 | 14.7 / 13.2 | 16.4 / 18.1 |
| trend 366 hours | 27.8 / 23.2 | 43.7 / 25.5 | 46.3 / 28.2 |
| trend 366 hours, cut ends | 27.8 / 27.6 | 39.8 / 42.9 | 56.6 / 48.1 |
| trend 366 days | 19.9 / 19.6 | 21.2 / 21.3 | 24.8 / 24.4 |
| trend one hour (sparse) | 4.3 / 4.3 | 4.9 / 5.1 | 6.4 / 6.4 |
| trend without records | 5.3 / 5.4 | 5.9 / 8.1 | 7.7 / 9.4 |
| trend of an unknown device | 4.5 / 7.3 | 5.3 / 9.3 | 6.4 / 11.5 |
| a thousand summaries | 26.8 / 29.5 | 38.3 / 46.7 | 54.6 / 70.9 |
| session 30 days, first | 617 / 662 | 617 / 662 | 617 / 662 |
| session 30 days | 611 / 589 | 781 / 683 | 789 / 742 |
| trend 30 days daily (history of one boot) | 7.5 / 11.5 | 8.4 / 13.7 | 9.3 / 16.1 |

| several readers or ingestion | p50, ms | p95, ms | max, ms |
|---|---|---|---|
| concurrent: 1 | 14.9 / 15.2 | 17.7 / 20.4 | 21.5 / 34.6 |
| concurrent: 4 | 65.8 / 68.2 | 148 / 170 | 154 / 175 |
| concurrent: 16 | 216 / 214 | 604 / 626 | 627 / 684 |
| ingestion: during ingestion | 18.7 / 18.3 | 30.9 / 29.5 | 54.7 / 55.8 |

Commit of one window in the store of 30 days, with against without what revision 0005 added: p50 6.5 against 6.2 ms and 7.0 against 6.6 ms; p95 13.3 against 12.9 ms and 10.1 against 9.3 ms.
In batches of 40 windows in a new store the relative cost is higher: 4.59 ms per window with the source of `bbe7c49`, 6.78 ms now. A device sends one window every five seconds, so only bulk loading notices it.

Section 8.3 compares the summary of 30 unbroken days with that of the source before the review.

### 6.3 Migration of a store with 30 days

A copy of an earlier 30-day store of revision `0004_session_history` (527,160 records, 1,286 MB) was opened twice, in two passes. The start that upgrades took 95 and 98 s, with the backup it writes first; the next start took 26 and 26 s. The database had 1,312 MB afterwards. All row counts were unchanged, the integrity checks passed, and the 720 hour rows equalled a full recount. The source file was not changed.

### 6.4 What was not repeated

The live, device, history and annotation benchmarks were not measured again: their queries did not change, and the workload above
contains their main operations. They were only run to show that they still work.

## 7. Limitations

- Refused for every real user until consent records are stored and served. That is a decision for the owner.
- A window counts in the bucket of its receipt. After a long time without a connection the windows of several hours can
  arrive in one bucket.
- A session with more than 20,000 episodes has no summary. Only a recording that lost very many single windows can have so
  many within days; its windows and its coverage stay readable. The refusal holds for the records as they are: a late window
  that fills a missing number can join two episodes and bring the session within the limit.
- The largest summary misses its proposed target of 3 s: p95 4.0 s with two readers (section 8.4). The owner accepted this as
  a limitation; the target is unchanged.
- Waiting summaries hold HTTP requests. The application admits 32 under `/api` at a time by default, so one computed and 31
  waiting summaries can fill them, and other operations then get 503. The interference benchmark had at most eight readers
  of summaries and did not measure this state.
- A browser that closes its connection does not stop its summary: the server is not told while it computes. Such a summary
  is computed to its end, and the next one waits for it.
- The shares are descriptive. They are not probabilities, and nothing here shows that the model detects stress in anyone.
- Storing a window costs more than before, because its hour is counted in the same statement (section 6.2).
- Several clients that ask only for analytics at the same time wait noticeably longer (section 6.2). No limit is set.
- `serve` ends a connection that was idle for five seconds. A client that is not a browser and keeps connections as long can
  lose a request to that moment (section 8.7).
- All figures come from one computer.

## 8. Corrections after the independent review (25 Dec 2026)

An independent review of the source raised seven findings. Each was reproduced on the reviewed source (tree
`d6417af1...`) before anything was changed. Six regression cases that fail there pass now; the cases that show the wrong
bounds pass on both, because only the documents were wrong.

### 8.1 Findings, reproduction and outcome

| finding | on the reviewed source | cause | correction |
|---|---|---|---|
| A. episodes without bound | **confirmed.** 509,764 single positive windows gave as many episodes: 408.76 s, 2053 statements, answer 194.1 MB, peak working set 1,352 MB. Four simultaneous summaries took every reader connection, and a cancelled one computed on to its end | the list was built whole before anything limited it; one connection for each summary | at most 20,000 episodes, else a refusal (section 8.2); one at a time; a cancelled one stops |
| B. wrong bounds in the documents | **confirmed.** "Half of the windows" does not hold when windows are missing: the numbers 0, 2, 4, ... give one episode for each window | the bound was derived for sessions without losses | [application-api-contract.md](../application-api-contract.md) section 1.4 states the bounds with their conditions; the counterexamples are tests |
| C. long sessions slow | **confirmed**, p95 2.9 s for 30 unbroken days. **The explanation given in this record before was wrong**: it named the size of the history | each look-up of up to 500 windows searched an index that does not contain the sequence number, so each one visited hundreds of thousands of index entries and rows | the look-ups search by sequence number (section 8.3) |
| D. effect on everything else unknown | **confirmed**, it had not been measured | - | `summary_interference_benchmark.py` (section 8.4) |
| E. trends of `device_live` only | **confirmed**; a simulated demonstration had empty trends | contract | optional `origin` |
| F. a window that is not ready reported as withheld | **confirmed** | no value in the contract | `not_ready` |
| G. `ConnectionResetError` in each workload pass | **explained**: a defect of the benchmark, not of the application (section 8.5) | an unused client connection | the benchmark renews its connection; nothing is suppressed |

### 8.2 Episodes: resources and limits

| | windows, positive | episodes | reviewed source | corrected source |
|---|---|---|---|---|
| 30 days, synthetic history | 509,764, 23,927 | 2,164 | answered in 3.02 s, 26 statements, answer 0.8 MB, peak working set 123 MB | answered in 562 ms, 24 statements, answer 0.8 MB, peak working set 117 MB |
| 30 days, every third positive | 509,764, about 170,000 | about 170,000 | answered in 168.49 s, 705 statements, answer 65.1 MB, peak working set 662 MB | refused, 409 in 594 ms, 6 statements, answer none, peak working set 122 MB |
| 30 days, all single | 509,764, 509,764 | 509,764 | answered in 408.76 s, 2053 statements, answer 194.1 MB, peak working set 1,352 MB | refused, 409 in 1.71 s, 6 statements, answer none, peak working set 138 MB |
| the largest answer | 20,000, 20,000 | 20,000 | not limited there | p50 2.61 s, p95 4.05 s with two readers (section 8.4) |

The fragmented stores are altered copies of the 30-day store. No recording like them exists; they show the cost only. In
one, every third window is positive and nothing is missing, slightly more than the frozen smoothing can produce. In the
other, every window is positive and every other number is missing.

What cannot be avoided is the answer: each episode takes about 380 bytes. What could be avoided was to keep every
position, every looked-up row and every episode of an unlimited list at once. The positions are now read in portions and
only the episodes are kept; the search ends at the first episode too many, before any end is looked up; the look-ups run in
batches of 500. The limit is far above a day of continuous wear (at most 17,280 windows) and above the 2,164 episodes of
the synthetic 30-day history. A longer list would need pages, which would change the operation incompatibly.

One summary is computed at a time, so summaries leave three of the four reader connections to everything else. Up to 32 wait,
further ones get 503 with `Retry-After`. Over HTTP the general limit of 32 requests in flight is normally reached before that
(section 7). Consent is asked for again after the wait. Two at a time were tried first. They
finished no more summaries, because reads of the encrypted store do not run in parallel, and other requests took longer:
beside two readers of fragmented sessions the p95 was 71 ms and the maximum 259 ms, against 30 and 87 ms with one
(development runs of 15 s).

Writing the answer needed a correction of its own. Built and written in one piece, 20,000 episodes stopped every other
thread for 80 to 116 ms; written in portions without a break, they made each of the many short steps of another request
wait up to 5 ms. They are now written 100 at a time, after the snapshot has ended, with a pause of 0.5 ms between.

### 8.3 The 30-day summary before and after

| 30 unbroken days, 509,764 windows, 2,164 episodes | reviewed | corrected |
|---|---|---|
| request, client p50 (two passes) | 2605 / 2627 ms | 611 / 589 ms |
| request, client p95 | 2934 / 2877 ms | 781 / 683 ms |
| in the service alone, median | 3.02 s | 562 ms |
| processor time, median | 3.06 s | 562 ms |
| snapshot held, median | 3.01 s | 511 ms |
| statements | 26 | 24 |
| answer | 821,400 bytes | 821,400 bytes |
| peak working set | 123 MB | 117 MB |
| working set after the last run | 124 MB | 116 MB |
| longest delay of the event loop | 26 ms | 16 ms |

The service figures are medians of 5 and 20 runs of the same script on the same store.

The limit of 1,000 ms for this summary is an engineering objective of this work. Nobody has approved it as a requirement, and
the owner decided to keep it as an objective (section 8.6).

### 8.4 Summaries beside everything else

The thresholds were written down before the first run. "Approved" marks limits that were approved for the workload of
section 6.1 and are applied here to a heavier one. Four synthetic devices stream, ordinary requests arrive at ten per
second, each scenario lasts 60 s.

The last column is the reviewed source under the same tool, load and limits. It could not be measured without help. With
eight readers of the 30-day summary an ordinary request was not answered within the client's 30 s (in a trial with scenarios
of 4 s), and further requests, the renewal of a credential among them, were refused with 503 because 32 authenticated requests were already in progress.
Either ended the run. For that column only, the client waits up to 15 minutes and a refused renewal counts as an unexpected
answer. A refusal is fast, so the latencies of that column look better than what a user met; and a reader without pauses
asks again at once after a refusal, which adds to the load.

| criterion | status | limit | corrected | met | reviewed source, for comparison |
|---|---|---|---|---|---|
| p95 of the ordinary requests, server side, ms | approved | ≤ 100 | 42.57 (`fragmented`) | yes | 27,177 (`concurrent`) (missed) |
| p95 of every ordinary operation, server side, ms | approved | ≤ 150 | 76.39 (`list_sessions`, `fragmented`) | yes | 39,778 (`get_device_health`, `concurrent`) (missed) |
| slowest ordinary request, server side, ms | proposed | ≤ 1000 | 83.9 (`fragmented`) | yes | 54,889 (`concurrent`) (missed) |
| notification to commit, p95, s | approved | ≤ 1 | 0.3261 (`concurrent`) | yes | 0.7027 (`fragmented`) |
| notification to commit, maximum, s | approved | ≤ 2 | 0.3399 (`concurrent`) | yes | 0.9061 (`fragmented`) |
| increase of that p95 over `normal`, s | proposed | ≤ 0.05 | 0.03289 (`concurrent`) | yes | 0.4131 (`fragmented`) (missed) |
| windows lost, repeated or not committed | approved | ≤ 0 | 0 | yes | 0 |
| answers with another status than expected | approved | ≤ 0 | 0 | yes | 12,020 (missed) |
| how late the event loop wakes up, p99, ms | proposed | ≤ 50 | 23.79 (`fragmented`) | yes | 218.9 (`fragmented`) (missed) |
| peak working set, MB | approved | ≤ 300 | 165 (`normal again`) | yes | 263.5 (`fragmented`) |
| reader connections never taken by summaries | proposed | ≥ 1 | 3 | yes | 0 (missed) |
| summary of 20,000 episodes in `fragmented`, p95, ms | proposed | ≤ 3000 | 4,046 | **no** | 5,977 (missed) |
| reads or connections still held after a scenario | proposed | ≤ 0 | 0 | yes | 0 |
| stop while four summaries run, s | approved | ≤ 10 | 1.254 | yes | 10.19 (missed) |
| what the stop left unfinished, or windows it lost | approved | ≤ 0 | 0 | yes | 1 (missed) |

| scenario | ordinary requests, server p95 and max, ms | commit p95, ms | event loop late, p99, ms | summaries answered | summary p50 / p95, ms | peak working set, MB |
|---|---|---|---|---|---|---|
| normal | 19.9, 34.0 | 293 | 19.2 | - | - | 116 |
| one | 19.6, 50.1 | 293 | 21.2 | month: 200: 6 | 661 / 938 | 130 |
| repeated | 36.6, 63.9 | 301 | 21.4 | month: 200: 86 | 670 / 956 | 140 |
| concurrent | 38.1, 79.3 | 326 | 20.2 | month: 200: 94 | 5341 / 6394 | 144 |
| cancelled | 28.9, 66.6 | 299 | 20.7 | cancelled: 120 | - | 144 |
| fragmented | 42.6, 83.9 | 311 | 23.8 | at the limit: 200: 34; over the limit: 409: 32 | 2610 / 4046; 295 / 1971 | 165 |
| normal again | 19.3, 29.0 | 290 | 19.7 | - | - | 165 |

| operation | p50 `normal`, ms | highest p50 / p95 / p99 of a scenario, ms | highest max, ms | in |
|---|---|---|---|---|
| `get_live_snapshot` | 4.6 | 7.3 / 37.9 / 47.8 | 65.0 | cancelled |
| `get_device_health` | 3.6 | 5.4 / 35.7 / 40.1 | 48.0 | cancelled |
| `list_session_inferences` | 16.8 | 25.6 / 56.9 / 73.8 | 73.8 | fragmented |
| `get_local_identity` | 1.0 | 1.1 / 3.7 / 4.4 | 4.4 | fragmented |
| `get_trends` | 5.6 | 10.6 / 37.3 / 66.6 | 66.6 | cancelled |
| `get_session` | 4.9 | 6.8 / 34.8 / 35.7 | 35.7 | concurrent |
| `list_sessions` | 11.6 | 21.5 / 76.4 / 83.9 | 83.9 | fragmented |
| `refresh_session` | 21.3 | 26.6 / 48.4 / 48.4 | 48.4 | fragmented |

The stop while four summaries of the 30-day session were asked for took 1.254 s, left nothing unfinished and lost 0 of the 12 windows sent just before. A summary that runs is finished, those that wait are refused.

**Missed, all of them proposed limits:** summary of 20,000 episodes in `fragmented`, p95.

### 8.5 The connection reset

The message came from the client end of the benchmark's own connection. That connection was not used while the benchmark
measured its idle baseline of several minutes. The server closes an idle connection after five seconds; Python's Windows
event loop reports the reset only when the client side of the pair shuts its socket at the next request, which httpx then sends on
a new connection. Reproduced with uvicorn and httpx alone, without any code of this project: nothing up to 125 s of idle
time, one message at 250 s and at 300 s, and the request that followed always succeeded. The benchmark now opens a new
connection before the baseline (`test_benchmark_client.py`). No exception is filtered, the event loop policy is
unchanged and the error output of every pass is kept. Both final passes ended without that message.

### 8.6 Contract changes before the first release

| change | effect on clients |
|---|---|
| `get_trends`: optional `origin`, default `device_live` | none without it |
| `AlertEpisode.interrupted_by`: new value `not_ready` | types must be generated again; a client that validates against the old list rejects such an answer |
| 409 `analytics_episode_limit_reached`, not retryable | show that there is no summary, offer the windows |

The first two were decided by the owner before the corrections. The database schema is unchanged: revision
`0005_session_analytics`.

Owner decisions after the final independent review (25 Dec 2026):

| subject | decision |
|---|---|
| limit of 20,000 episodes, 409 `analytics_episode_limit_reached` | accepted |
| one summary at a time, with a bounded number waiting | accepted |
| proposed 3 s for the largest summary, missed with p95 4.0 s | accepted as a documented limitation; the proposed target stays 3 s |
| 1,000 ms for the summary of 30 unbroken days | stays an engineering objective, not an approved requirement |

That review also corrected two statements of the documents, without a change of the source or of a measured result. The
contract had said that only a deletion could change the outcome of the 409. The reviewer showed a session that went from
20,001 to 20,000 episodes when one missing positive window was added. And the 32 summaries that may wait had not been told
apart from the 32 HTTP requests that the application admits.

### 8.7 Found during the corrections

- An abandoned summary of a session without positive windows was still computed to its end by the first form of the
  correction. A regression case found it; a test and mutant M507 cover it.
- Three new mutants survived or ran into the time limit at first. One test was added and two were made stricter.
- Two defects of the new benchmark were corrected before its first measurement: batches that the store took for repeated
  ones, and more devices than the gateway manages.
- The first complete verification stopped at the repeated runs, 59 of 60. An older test of the device revocation expected a request
  and its checks to finish within the 1.0 s of a simulated disconnect; under load the request took 1.7 s. The application had
  answered correctly. The test failed again when it was delayed on purpose; it now ends the disconnect itself. The complete
  verification was repeated afterwards, and section 4 describes the second one.
- The first official run of the interference benchmark ended in its last scenario: "Server disconnected without sending a
  response". The benchmark's client kept idle connections for five seconds, exactly as long as the server, and sent the renewal
  of a credential, which was due every five seconds, on a connection that the server was closing. With uvicorn and httpx alone,
  without code of this project, 158 of 360 requests failed after 4.97 to 5.00 s of idle time (there with a read error, another
  form of the same closed connection), and none of 600 when the client gave its connections up after two seconds. The
  interference benchmark now does so. Limits, load and application are unchanged, and the run was made again. The workload benchmark still uses the client's default; a request lost
  this way would end a pass with an error, and both passes were complete.
- An earlier development run of that benchmark had ended without a result. Its error output had not been kept. The same cause
  is likely but cannot be shown.

### 8.8 Database, migration and backup after the corrections

The corrections changed no table, index, trigger or migration; the schema, the migration and the store are the reviewed files.
The upgrade was measured again all the same (section 6.3): 95.4 and 97.8 s with the backup against 89.1 and 87.8 s before the
review, later starts 26.4 and 25.9 s against 23.8 and 24.2 s. Nothing in the
upgrade had changed; the two were measured on different occasions, and the cause of the difference was not examined.

| property | shown by |
|---|---|
| no row changed, hour counts equal a full recount, both indexes present | the upgrade of 30 days; `test_upgrading_a_populated_store_adds_the_indexes_and_changes_no_row` |
| an upgrade that fails or is interrupted leaves the previous revision | `test_an_upgrade_that_fails_or_is_interrupted_leaves_the_store_at_its_revision` |
| deletion, cascade and retention keep the hour counts right | `test_the_hour_counts_follow_the_records_through_everything_that_changes_them`, `test_a_deleted_session_leaves_nothing_in_a_summary_or_a_trend` |
| restore of the present and of the previous revision | `test_a_restore_brings_back_the_summary_of_what_the_backup_holds`, `test_a_restored_backup_of_the_previous_revision_is_upgraded_and_answers_alike` |
| a copy damaged in any page, also the first or one of the schema, is rejected | `test_a_damaged_copy_fails_verification`, mutant M481 |
| a backup that fails its verification leaves no partial file, and a refused restore leaves the database as it was | `test_persistence_store.py` (`test_a_backup_copy_that_fails_verification_is_removed_and_reported`; `test_restore_refuses_unusable_backups`) |

## 9. Reproduction

From `software/backend` with the development environment; `DIR` and `DIR2` outside the repository:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_analytics_rules.py tests\test_session_analytics.py tests\test_trends.py tests\test_analytics_consent.py tests\test_analytics_persistence.py tests\test_analytics_lifecycle.py tests\test_analytics_oracle.py tests\test_analytics_bounds.py tests\test_analytics_guide.py tests\test_benchmark_client.py
.\.venv\Scripts\python.exe -m auralis_backend export-contracts --check
.\.venv\Scripts\python.exe tools\session_analytics_demo.py
.\.venv\Scripts\python.exe tools\mutation_check.py --control --jobs 3
.\.venv\Scripts\python.exe tools\mutation_check.py --jobs 5
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --data DIR
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --populate --one-boot --data DIR2
.\.venv\Scripts\python.exe tools\session_workload_benchmark.py --data DIR --out <file>
.\.venv\Scripts\python.exe tools\session_analytics_benchmark.py --daily DIR --one-boot DIR2 --out <file>
.\.venv\Scripts\python.exe tools\summary_interference_benchmark.py --prepare --one-boot DIR2 --data DIR3
.\.venv\Scripts\python.exe tools\summary_interference_benchmark.py --data DIR3 --out <file>
```
