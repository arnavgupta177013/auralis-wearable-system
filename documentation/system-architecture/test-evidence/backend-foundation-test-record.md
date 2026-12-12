# Backend gateway foundation: test and reproducibility record

| item | value |
|---|---|
| date | 2026-12-12 |
| branch, base | `feature/backend-gateway-foundation`, from `main` at `8d0a0230ee2070f416ebf47e201f4664cc126450` (the work is uncommitted, so HEAD is still that commit). `origin/main`, freshly fetched at closure, is the same commit: 0 commits ahead or behind |
| host | Windows 11 Home 10.0.26300, PowerShell 5.1 and Git Bash |
| backend environment | `software/backend/.venv` (git-ignored), CPython 3.11.6, created by `py -3.11 -m venv` |
| research environment | the shared research environment, used read-only with `PYTHONDONTWRITEBYTECODE=1`; `pip freeze --all` identical before and after |
| BLE client environment | `software/ble-reference-client/.venv`, unchanged (`pip freeze --all` identical before and after) |
| evidence class | **HOST** only: synthetic inputs, golden vectors, and the existing research test tiers. No device, radio or person was involved. |

## 1. Environment and dependencies

| item | value |
|---|---|
| Python requirement | `>=3.11,<3.12` (`pyproject.toml`) |
| resolver | pip-tools 7.7.0 (`pip-compile --allow-unsafe --generate-hashes --no-emit-index-url --strip-extras`); pip 26.3.1, setuptools 84.2.1, wheel 0.48.0 |
| direct runtime dependencies | fastapi >=0.115, pydantic >=2.9,<3, pydantic-settings >=2.6,<3, uvicorn >=0.32, auralis-ble-reference-client ==1.1.0 (local, editable) |
| resolved runtime versions | fastapi 0.168.0, starlette 1.10.0, pydantic 2.14.4, pydantic-core 2.50.5, pydantic-settings 2.16.4, uvicorn 0.56.0 |
| direct development dependencies | bandit, coverage, httpx2, hypothesis, jsonschema, mypy, pip-audit, pip-tools, pytest, ruff, setuptools, wheel |
| resolved development versions (selection) | bandit 1.9.4, coverage 7.18.0, httpx2 2.18.1, hypothesis 6.173.2, jsonschema 4.26.0, mypy 2.4.1, pip-audit 2.10.1, pytest 9.2.0, ruff 0.17.7 |
| locks | `requirements/runtime.txt`: 16 pins, SHA-256 `b3a303fe…a744`; `requirements/development.txt`: 71 pins, SHA-256 `a782c642…1817`. Every pin carries hashes. The environment holds 73 distributions: the 71 locked ones plus the two local editable packages. |
| platform notes | Windows-tested only. No compiled extension is built from source; every wheel in the locks is a binary or pure-Python wheel from PyPI. |
| integration with the reference client | installed as a package (`software/ble-reference-client/pyproject.toml`, new); no `sys.path` edits and no copy of its protocol code (checked by `test_packaging.py`) |

**Installation and verification commands.** These are in [software/backend/README.md](../../../software/backend/README.md),
sections "Environment" and "Verify".

**Reproduction in a fresh environment (final source).** After the last source change, a second environment was
created in a temporary directory outside the repository, built only from the documented commands:

1. `py -3.11 -m venv`
2. `pip install --require-hashes --no-deps -r requirements/development.txt`
3. `pip install --no-deps --no-build-isolation -e ../ble-reference-client -e .`

| check | result |
|---|---|
| interpreter | CPython 3.11.6 (64-bit, Windows) |
| lock integrity | `--require-hashes` install of the 71 pins: exit 0; lock SHA-256 unchanged from the audited ones |
| runtime and development consistency | `test_packaging.py` (runtime lock = development lock restricted to runtime) passed in this environment |
| `pip check` | No broken requirements found |
| distributions | 73 (71 locked + the two local packages) |
| imports | `auralis_backend`, `auralis_ble` 1.1.0 |
| configuration | `check-config`: exit 0 |
| contracts | `export-contracts --check`: exit 0 |
| test suite | **489 passed**, 0 failed, 0 skipped (13.1 s) |
| total time | 83 s including downloads |

It needs neither the research workspace nor the dataset. The environment was deleted afterwards. (An earlier
reconstruction during development ran 364 tests; it predates the final source and is superseded by this one.)

**Runtime-only environment.** To show that the server does not depend on development packages, an environment
was built with the runtime lock only, by the procedure in the README ("Runtime-only environment"): the two local
packages were built as wheels with the development environment, and a venv created with `--without-pip` received
`requirements/runtime.txt` (`--require-hashes --no-deps`) and the two wheels (`--no-deps`).

| check | result |
|---|---|
| contents | exactly the 16 runtime pins plus the two local packages (compared programmatically with the lock: equal); no pip, setuptools, wheel, pytest, Hypothesis, httpx, mypy |
| `pip check` | No broken requirements found |
| imports from the installed copy (isolated mode, outside the checkout) | `auralis_backend`, its BLE gate, compatibility and mapping, `auralis_ble` |
| `check-config` | exit 0; a non-loopback bind: exit 2 |
| `serve` with health checks, then CTRL_BREAK | start-up 1.06 s; `/health/live` 200; `/health/ready` 200; planned path 404; foreign Host 400; stop 1.56-1.67 s; **exit 0**; last log line `app.exit` `stopped_cleanly` (two runs) |
| `export-contracts` | refuses cleanly outside a checkout: "needs a repository checkout", exit 1 |

The README procedure was then executed exactly as written (in PowerShell) and gave the same results. Both runtime
environments and the wheels were deleted, as were the `build/` and `egg-info` directories that the wheel builds
had created in the checkout.

**Known dependency limitations.**

- `httpx2` replaces `httpx` as the test-client transport, because the pinned Starlette uses it. It is a development
  dependency only.
- `pip-audit` needs network access to its vulnerability database.
- The locks were resolved on Windows for CPython 3.11. Another platform may need a re-lock, which the commands in
  the README reproduce.

## 2. Backend test suite

Command, from `software/backend`: `.\.venv\Scripts\python.exe -m pytest`. pytest runs with `--strict-markers
--strict-config`, every warning is an error, and Hypothesis is derandomised with no example database.

| measure | count |
|---|---|
| collected (discovered = selected) | 489 |
| executed | 489 |
| passed | 489 |
| failed, errors | 0, 0 |
| skipped, expected failures, unexpected successes | 0, 0, 0 |
| duration | 11.8 s; 22.8 s under coverage; exit status 0 |

| file | tests | area |
|---|---|---|
| `test_ble_compatibility.py` | 106 | compatibility assessment: versions, identities, capabilities, security levels, DEVICE_INFO layout, firmware-header cross-checks, property tests |
| `test_ble_gate.py` | 59 | session state transitions, admission, reconnection, boot transitions, identity conflicts, stale-state rejection, random sequences |
| `test_event_mapping.py` | 49 | every EVENT kind and code value → canonical model; unknown kinds refused; property test over bit sets |
| `test_settings.py` | 47 | typed configuration, safe defaults, loopback-only binding (every non-loopback form refused, also with TLS files; the former exposure switch refused), TLS file rules, unknown variables refused |
| `test_contracts.py` | 44 | generated contracts equal the committed ones, examples validate, no device-control operation, planned endpoints not served, error catalogue |
| `test_status_hardware_rules.py` | 27 | every device-status hardware rule, with the reference validator as oracle |
| `test_boundary_paths.py` | 24 | Host header, chunked and abandoned bodies, failure after the response started, error envelope, UTC and finite-number primitives, logging |
| `test_http_api.py` | 21 | health semantics, security headers, request ID, size limits, containment, access log |
| `test_serve_process.py` | 19 | exit-status table; the real `serve` process: clean stop (exit 0, complete shutdown, no traceback), address in use (exit 3), invalid configuration (exit 2); `serve` control flow with a stand-in server (no socket): non-loopback refusal, no start, incomplete shutdown, exit after listening, signal handlers restored; the `export-contracts` command |
| `test_runtime_support.py` | 18 | redaction, exception frames, lifecycle registry, task supervisor, reconnect policy, CLI |
| `test_domain_contracts.py` | 17 | fixture corpus (333 records) through the domain models and the reference validator; property tests |
| `test_record_identity.py` | 16 | record keys: re-delivery keeps its key; identical consecutive observations get two; reused `boot_id` (first session again, sequences back) and device time going back start a new boot generation; gaps name it; bounded boot history |
| `test_wire_writers.py` | 10 | the test wire writers are checked against the golden vectors |
| `test_packaging.py` | 9 | declarations = `.in` files; locks, hashes and ranges; installed environment = lock; no `sys.path` edits |
| `test_compatibility_policy_boundaries.py` | 8 | retired code 2 decoded but refused under both minors and never classified as P1 or a future board; newer-minor opt-in: true minor kept, appended fields ignored, unknown enum values refused, unknown types skipped; `known_only` is the default |
| `test_time_bounds.py` | 5 | provisional delivery limit named in the method; clock-rate tolerance and outward rounding; wraparound age; true instant inside the bounds (property test) |
| `test_ble_stream.py` | 5 | fragment reassembly limits and transport sequence gaps |
| `test_model_identity.py` | 5 | frozen Model D identity recomputed from the frozen artifacts |

By category:

| category | tests |
|---|---|
| BLE compatibility | 106 + 8 = 114 |
| state transitions, reconnection, record identity | 59 + 16 = 75 |
| domain validation and time | 17 + 27 + 49 + 5 = 98 |
| configuration | 47 |
| lifecycle, process and health | 19 in `test_serve_process.py`, the lifecycle tests in `test_runtime_support.py` and the health tests in `test_http_api.py` |
| contract consistency | 44 |
| security-oriented | host and size limits, redaction, containment, loopback-only binding (twice), unknown configuration, no device control, raw-path logging |
| property-based (Hypothesis) | 11 test functions in 7 files |

**Negative checks of the new packaging test.** `test_packaging.py` was run against altered temporary copies of the
requirement files; the real files were unchanged, as their SHA-256 confirmed. It detected all five drifts:

- a changed range in `runtime.in`
- a development dependency missing from `development.in`
- a pin without hashes
- a runtime pin that diverges from the development lock
- a pin outside its declared range

## 3. Static analysis, coverage, dependency audit

| check | command | result |
|---|---|---|
| ruff lint | `python -m ruff check src tests tools` | All checks passed |
| formatting | `python -m ruff format --check src tests tools` | 55 files already formatted |
| typing | `python -m mypy src` (strict) | Success: no issues found in 33 source files |
| security analysis | `python -m bandit -q -c pyproject.toml -r src` | exit 0, no findings |
| dependency audit, runtime | `python -m pip_audit --require-hashes --disable-pip --no-deps -r requirements\runtime.txt` | No known vulnerabilities found (audit completed online, 2026-12-12). Not repeated at closure: the dependency inputs did not change (both locks and `.in` files have the audited SHA-256) |
| dependency audit, development | the same with `requirements\development.txt` | as above |
| installation | `pip check` | No broken requirements found |
| contracts | `python -m auralis_backend export-contracts --check` | exit 0 (the committed contracts equal the generated ones) |

The tests are not type-checked. `mypy` is configured for `src` only; on `tests` it reports missing annotations of
pytest fixtures. This is a recorded limitation, not a suppressed defect.

**Narrow suppressions.** There are no file-wide or rule-wide exclusions, and coverage excludes nothing. Each
suppression names its rule and covers one line.

| where | suppression | reason |
|---|---|---|
| `api/health.py` (2) | `noqa: B008` | FastAPI's `Depends` idiom |
| `api/middleware.py` | `noqa: BLE001` | last-resort request containment |
| `contracts/generate.py` | `noqa: PLC0415` | a deferred import that avoids configuring logging on import |
| `contracts/planned_api.py` | `noqa: PLR0915` | one declaration per planned operation |
| `contracts/planned_api.py` | `noqa: PLC0415` | a generator-only import |
| tests | `noqa: S104` (5) | binding `0.0.0.0` is the input under test |
| tests | `noqa: DTZ001` (1) | a naive datetime is the input under test |
| tests | `type: ignore` (8) | keyword forwarding in the test harness (3), assignments to frozen models (2), Windows-only `signal` and `socket` constants (2), the removed exposure keyword passed on purpose (1) |

**Coverage.** Commands: `coverage erase`, `coverage run -m pytest`, `coverage combine`, `coverage report` (branch
mode). Since the closure, coverage also measures the server processes that `test_serve_process.py` starts
(`[tool.coverage.run] patch = ["subprocess"]`); nothing is excluded.

| measure | value |
|---|---|
| statements | 2933 / 3012 = 97.4 % |
| branches | 546 / 582 = **93.8 %** |
| combined (coverage.py "Cover") | 96.8 % |

Critical components, by branch coverage; the target is at least 90 % each:

| component | statements | branches | |
|---|---|---|---|
| `ble/gate.py` | 472 / 482 | 149 / 162 | 92.0 % |
| `settings.py` | 80 / 82 | 23 / 24 | 95.8 % |
| `ble/compatibility.py` | 290 / 295 | 83 / 86 | 96.5 % |
| `domain/device_status.py` | 243 / 244 | 79 / 80 | 98.8 % |
| `__main__.py` (added at closure: exposure guard, exit status) | 83 / 83 | 22 / 22 | 100 % |
| `ble/stream.py`, `ble/reconnect.py`, `ble/mapping.py`, `domain/telemetry.py` | all | all | 100 % |
| `lifecycle.py`, `observability.py`, `api/middleware.py` | all | all | 100 % |

The branches of `ble/gate.py` that are not reached are invariant guards (`RuntimeError` for states that the
public methods cannot produce) and two defensive conditions; every branch of the new record-identity logic is
reached.

Below 90 % branch coverage, all outside the critical list:

- `runtime.py`, 58 %: platform branches of the signal handling.
- `contracts/generate.py`, 83 %, and `contracts/examples.py`, 62 %: write paths of the exporter.
- `api/errors.py`, 50 %: type guards in handlers that are registered for exactly that type, so unreachable.
- `domain/application.py`, 50 %: validators of planned models.
- `domain/common.py`, 83 %: the `_finite` raise, which is unreachable because `allow_inf_nan=False` refuses first.
- `contracts/planned_api.py` (statements 84 %): the bodies of planned handlers, which raise `NotImplementedError` and
  are never served.

**A correction to earlier figures.** The interim figure of "95 %" quoted during development was the combined
statement-and-branch figure, not branch coverage. Branch-only coverage was then 88.8 %. The gaps were:

- the event mapping: six of eight event kinds were never mapped
- middleware edge cases
- logging edge cases

Tests were added for all of them; the coverage files were not changed.

## 4. Mutation verification

Command: `.\.venv\Scripts\python.exe tools\mutation_check.py`. The tool:

- copies `src` into a temporary directory and proves the copy, not the installed package, is imported
- applies one mutant at a time and runs only the mutant's targeted tests
- hashes the 33 source files before and after the run

| measure | value |
|---|---|
| mutants | 47 (38 before the closure; M29 re-anchored; M39-M47 added) |
| killed (behavioural detection: a targeted test failed) | 47 |
| survived | 0 |
| compile-time or static-check detections, incidental failures to import | 0, 0 |
| working tree after the run | unchanged (33 files hashed) |
| duration | 99 s of mutant runs; exit status 0 |

| mutant | file | safeguard removed |
|---|---|---|
| M01 | ble/compatibility.py | missing mandatory capability accepted |
| M02 | ble/compatibility.py | newer minor accepted |
| M03 | ble/compatibility.py | retired Rev C identity accepted |
| M04 | ble/compatibility.py | invalid board/revision accepted |
| M05 | ble/compatibility.py | undefined capability bits of a known minor accepted |
| M06 | ble/compatibility.py | state commands on Just Works accepted |
| M07 | ble/compatibility.py | model identity not checked |
| M08 | ble/compatibility.py | synthetic data on a physical transport accepted |
| M09 | ble/compatibility.py | DEVICE_INFO length not checked |
| M10 | ble/compatibility.py | unknown security level accepted |
| M11 | ble/compatibility.py | unflagged simulator records accepted |
| M12 | ble/gate.py | incompatible device admitted |
| M13 | ble/gate.py | same-boot identity conflict ignored on reconnect |
| M14 | ble/gate.py | protocol minor change mid-connection ignored |
| M15 | ble/gate.py | data origin change mid-connection ignored |
| M16 | ble/gate.py | records admitted before SESSION_START |
| M17 | ble/gate.py | undeclared record type admitted |
| M18 | ble/gate.py | missing GATT profile accepted |
| M19 | ble/gate.py | unencrypted link report ignored |
| M20 | ble/gate.py | illegal connected() call replaces the live connection |
| M21 | ble/gate.py | changed in-stream DEVICE_INFO ignored |
| M22 | ble/gate.py | status naming another board accepted |
| M23 | ble/gate.py | DEVICE_INFO deadline not enforced |
| M24 | domain/telemetry.py | non-OP1 threshold accepted |
| M25 | domain/telemetry.py | decision on a withheld window accepted |
| M26 | ble/stream.py | transport sequence gaps hidden |
| M27 | observability.py | physiological values logged |
| M28 | observability.py | exception messages logged |
| M29 | settings.py | non-loopback bind address accepted by the configuration |
| M30 | api/middleware.py | untrusted Host accepted (DNS rebinding) |
| M31 | ble/gate.py | event time given an invented lower bound |
| M32 | model_d.py | frozen model digest drifted |
| M33 | domain/device_status.py | EDA excitation without permission accepted |
| M34 | domain/device_status.py | EDA excited during the power interlock accepted |
| M35 | api/middleware.py | raw request path logged |
| M36 | settings.py | misspelt configuration variable ignored |
| M37 | ble/mapping.py | raised and cleared faults swapped in the event mapping |
| M38 | api/middleware.py | request without a Host header accepted |
| M39 | \_\_main\_\_.py | `serve` reaches the server for unvalidated non-loopback settings |
| M40 | \_\_main\_\_.py | an incomplete shutdown reported as a clean stop |
| M41 | ble/gate.py | a reused `boot_id` (first session since boot) not separated |
| M42 | ble/gate.py | a restarted inference sequence under a known `boot_id` not separated |
| M43 | ble/gate.py | device time going back under a known `boot_id` not separated |
| M44 | ble/gate.py | identical status observations at different times merged |
| M45 | ble/gate.py | a re-sent status kept apart from the original (header in the identity) |
| M46 | ble/gate.py | a repeated session counter merges two SESSION_STARTs |
| M47 | ble/mapping.py | upper time bound not widened for the device clock rate |

**Limitations of the mutation check.**

- The mutants are hand-chosen at critical rules; this is not exhaustive mutation testing.
- Only the targeted tests run for each mutant.
- No firmware mutation was needed: no firmware or wire-format input changed.

## 5. Live start-up and shutdown

Command: `python -m auralis_backend serve`, on loopback (development environment, port 8799; the runtime-only
results are in section 1). The process was stopped with CTRL_BREAK.

| check | result |
|---|---|
| start-up to `/health/live` 200 | 1.08 s |
| `/health/ready` | 200, planned components `not_implemented` |
| `Server` header | absent |
| security headers | `nosniff`, `no-store`, `x-request-id` present |
| `/api/v1/devices` | 404 (planned, not served) |
| `/docs` | 404 (off by default) |
| foreign Host | 400 |
| access log | route templates and `(unmatched)` only |
| shutdown | `app.stopping`, then `app.stopped` with `unfinished_tasks: []`, then `app.exit` (`status` 0, `outcome` `stopped_cleanly`); 1.64 s |
| exit status | **0** |

**Windows exit status 3: cause and correction.** Before the closure, the clean stop above exited with 3.

- **Cause.** Uvicorn 0.56 captures SIGINT, SIGTERM and (on Windows) SIGBREAK during its run and, after its graceful
  shutdown, re-raises the captured signal with `signal.raise_signal`. With Python's default handlers, SIGINT
  becomes `KeyboardInterrupt`, which `uvicorn.run` absorbs (exit 0), but SIGBREAK has no Python handler, so the C
  runtime's default action ends the process with `_exit(3)`. Status 3 is also Uvicorn's own `STARTUP_FAILURE`, so a
  completed shutdown and a failed start were indistinguishable. It was neither the test harness nor a Uvicorn
  defect, but an interaction the application can control.
- **Correction.** `serve` now runs `uvicorn.Server` itself, installs handlers for the stop signals that only ask
  for a graceful exit (so the re-raised signal is absorbed), restores the previous handlers afterwards, and returns
  a status computed from what happened: 0 stopped cleanly, 1 shutdown incomplete (lifespan shutdown not completed
  or tasks left unfinished), 2 invalid configuration, 3 never listened. A `SystemExit` after the server listened is
  re-raised, never converted. No exit status is suppressed.
- **Regression tests** (`test_serve_process.py`): the real process stopped with CTRL_BREAK exits 0 with the
  `app.*` sequence `starting, started, stopping, stopped, exit` and no traceback; a port held by another socket
  gives 3 with `app.exit` `startup_failure` at ERROR level; invalid configuration gives 2 and starts nothing.
  Mutant M40 shows that an incomplete shutdown cannot be reported as 0.

**Configuration CLI.**

| command | exit |
|---|---|
| `check-config` | 0 |
| bind `0.0.0.0`, a LAN address or a host name, with or without TLS files | 2 (no setting enables exposure) |
| the former `AURALIS_BACKEND_ALLOW_NETWORK_EXPOSURE` | 2 (refused as unknown) |
| a misspelt variable (`AURALIS_BACKEND_PORTT`) | 2 (refused by name) |

## 6. Existing regression suites

| suite | command | result |
|---|---|---|
| BLE reference client (bleak adapter check, its own environment, no radio) | `.\.venv\Scripts\python.exe -m unittest discover -s tests` | 5 tests, OK |
| research and embedded, selfcontained tier (baseline, before the work) | `python -m tests.run_tests selfcontained` | discovered 362, selected and ran 321: 320 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0; 41 not selected; **PASS**, 210 s |
| the same, after the work | same | identical counts, **PASS**, 207 s |
| BLE reference client, rerun at closure | same | 5 tests, OK |
| research and embedded, full tier, first run | `python -m tests.run_tests full` | discovered, selected and ran 362: failures 0, **errors 1**, expected failures 1; **FAIL** (see below) |
| full tier, run under the established procedure | same | discovered, selected and ran 362: 361 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0, **skips 0**; **PASS**, 464 s |

**Not selected in selfcontained (41).** The tier-selection markers say why:

- dataset 7
- local artifacts 38

The two groups overlap in 4 tests; the union is 41.

The expected failure is the existing, documented one: the training PPG quality rule.

**The full-tier error and its cause.**

- **What failed.** `tests.test_round2.Artifacts.test_outputs_verify` rewrites its own verification output,
  `results/reviewer_runs/round2/_partial/round2_verification.json`, which is one of the temporary prerequisite copies.
- **Why.** For this run the copies had been marked read-only, a step the established procedure does not have. The
  write therefore failed with `PermissionError`. No file changed: the cleanup found 0 changed hashes.
- **The rerun.** The rerun used the established procedure, with writable copies and a hash comparison at cleanup.
  `test_outputs_verify` then completed with `"all_ok": true`.
- **What the rerun shows.** The cleanup re-hash of every copy (below) found no change, so the rewritten output is
  byte-identical to the historical file.

**Full-tier prerequisites (established procedure).**

- **Copy.** The 542 restricted files (11,001,778 bytes; WESAD-derived research outputs) were copied from the research
  workspace into git-ignored, untracked, previously absent paths in the worktree.
- **Checks before copying.** Every destination was first checked to be absent, git-ignored and untracked, and the
  SHA-256 of source and copy were equal for every file.
- **Cleanup after each run.**
  - every copy was re-hashed and deleted, using an inventory kept outside the repository
  - the 7 directories that the copy created were removed
  - every source was re-hashed
- **First run:** 542 removed, 0 remaining, 0 directories left, 0 copy hashes changed, 0 source hashes changed.
- **Rerun:** 542 removed, 0 remaining, 0 directories left, 0 copy hashes changed (including the rewritten
  verification output), 0 source hashes changed.
- **Dataset.** The WESAD dataset was read in place by the dataset tests; it was not copied and not modified.

This regression is local only: a fresh clone cannot reproduce the full tier.

**Not rerun at closure.** The closure changed only `software/backend/`, documentation and two files of the
reference client that are not code (`README.md`, `.gitignore`). No tracked file under `firmware/`, `research/`,
`software/ml-models/`, `tests/`, `hardware/` or `testing/` differs from the base, so the inputs of the research and
embedded tiers are those of the PASS runs above. The firmware matrix was not repeated for the same reason.

## 7. Integrity checks

| check | result |
|---|---|
| protected files (frozen Model D header and JSON, feature contract, inference pipeline, firmware identity, golden vectors, telemetry schemas; 20 files) | SHA-256 equal to the baseline taken before the work, 20 / 20 |
| retained local evaluation summary `software/ml-models/wesad_edge_model/results/metrics/embedded_gating_evaluation_summary.json` | SHA-256 `89ddce2bf49d9420aa89645aae9398fe216db8c1383425ea710822509fc488b8` before and after; untracked; never staged |
| firmware sources, wire format, telemetry schema, hardware identity tables | unchanged (no tracked file under `firmware/` or `documentation/system-architecture/telemetry/` modified) |
| reference client code (`protocol.py`, `session.py` and the rest of `auralis_ble/`) | unchanged; only `pyproject.toml` (new), one README line and one `.gitignore` line (`*.egg-info/`, so build metadata can never be staged) |
| research and BLE client environments | `pip freeze --all` identical before and after (rechecked at closure: 22 and 5 lines, identical) |
| new or changed files | UTF-8, no trailing whitespace, a final newline, and consistent line endings (`implementation-status.md` keeps its CRLF endings); all relative Markdown links resolve |
| naming | no names of external events, prompt numbers, automation labels, personal names or local paths in new or changed files |
| residue | none: temporary environments, wheels, `build/` and `egg-info` directories and coverage data removed; ignored tool caches (`.venv`, `.mypy_cache`, `.ruff_cache`, `.hypothesis`, `__pycache__`) remain |
| staged files | 0 |

## 8. Limitations of this evidence

- Everything here is host evidence on synthetic data, golden vectors and the existing research tiers. No BLE radio,
  pairing, device, phone or person was involved.
- The quality targets in [backend-verification-strategy.md](../backend-verification-strategy.md) section 2 were
  **not measured**: latency, endurance, memory, frontend and physical targets. Only the coverage target was
  measured.
- Durations are from one run on one machine.
- The time bounds rest on two provisional, unmeasured values: the 15 s delivery limit and the 1,000 ppm
  clock-rate tolerance (backend-data-contracts.md section 5). Their physical measurement is listed in the
  verification strategy, section 3.
- Boot-reuse detection was verified with synthetic SESSION_START sequences only; the real device's reboot and
  reconnect reports are a physical verification item.
