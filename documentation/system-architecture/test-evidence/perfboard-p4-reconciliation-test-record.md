# Test record: perfboard P4 hardware reconciliation (2026-12-13)

Scope: firmware, backend gateway, reference client, tests and documents reconciled with the perfboard assembly manual
rev P4 (12 Dec 2026). Branch `fix/perfboard-p4-hardware-reconciliation`, base `3437875`. Everything below is
**host-tested and compile-verified only**. No device was flashed, nothing was measured on hardware, no BLE radio was
used, and no person was connected to anything.

Design and findings: [perfboard-p4-hardware-integration.md](../perfboard-p4-hardware-integration.md),
[perfboard-p4-assembly-manual-correction-register.md](../perfboard-p4-assembly-manual-correction-register.md).
The P1 record ([perfboard-p1-reconciliation-test-record.md](perfboard-p1-reconciliation-test-record.md)) is kept as
history; only its three references to the removed P1 design documents were changed to commit-pinned references
(§9).

Environment: Windows 11, CPython 3.11.6 (shared research environment, unchanged: package list identical before and
after), MSVC host compiler (`/W4 /WX`), arduino-cli 1.6.0, esp32 core 3.1.3, riscv32-esp-elf-gcc / xtensa-esp-elf-gcc
13.2.0 (esp-13.2.0_20240530). Backend: its own development environment (`software/backend/.venv`); the only change
there is the editable reference client's version metadata (1.1.0 → 1.2.0).

## 1. Research and embedded test tiers (run from `software/ml-models/wesad_edge_model`)

| command | result |
|---|---|
| `python -m tests.run_tests full` (reconciliation) | discovered 382, selected 382, ran 382: 381 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0, **skips 0**; **PASS**, 669 s |
| `python -m tests.run_tests full` (**final source, §11**) | discovered 386, selected 386, ran 386: 385 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0, **skips 0**; **PASS**, 434 s |
| `python -m tests.run_tests selfcontained` (reconciliation) | discovered 382, selected 341, ran 341: 340 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0; 41 not selected (dataset 7, local artifacts 38, overlapping in 4); **PASS** |
| `python -m tests.run_tests selfcontained` (**final, closure review, after the last test edit**) | discovered 386, selected 345, ran 345: 344 passed + 1 expected failure; failures 0, errors 0, unexpected successes 0; 41 not selected (unchanged); **PASS** |

Baseline at `3437875`: discovered 362, selfcontained ran 321, full ran 362 (P1 record). The 20 added tests are P4
identity, USB_DET divider, motion driver, retired-P1 and protocol 1.2 compatibility tests; no test was removed or
weakened. The expected failure is the existing, documented one (training PPG quality rule), unchanged.

**Corrections found by the tiers.** A first selfcontained run failed one test: `FirmwareBuildTool.
test_firmware_version_parsed` still expected firmware 0.5.0; it now expects 0.6.0 (the version was deliberately
bumped). The BLE `protocol` group now runs 21 checks (one P4 identity check added), and its exact-count floor in
`BleHostGroups.MIN_CHECKS` was raised from 20 to 21. The full tier ran before that floor change; the final
selfcontained run includes it, and the floor change cannot affect the dataset and local-artifact tests that only the
full tier adds.

**Full-tier prerequisites (established procedure; writable copies).** The same 542 restricted WESAD-derived files
(11,001,778 bytes; `results/reviewer_runs/**`, `results/metrics/features_w20.csv`,
`results/metrics/stepc_condition_order.csv`, `../wesad_baseline/out/features.csv`) were copied from the research
workspace into git-ignored, untracked, previously absent paths. Before copying, every destination was checked to be
absent, git-ignored and untracked; source and copy SHA-256 were equal for every file. The copies were left
**writable** (the read-only step of an earlier run is not part of the procedure). After the run every copy was
re-hashed and deleted using an inventory kept outside the repository: **542 removed, 0 remaining, 0 directories
left (7 created, 7 removed), 0 copy hashes changed, 0 source hashes changed.** The WESAD dataset was read in place by
the dataset tests (not copied, not modified). This regression is local only: a fresh clone cannot reproduce the full
tier.

Other ignored files under `software/ml-models/wesad_edge_model` (`models/roundtrip_windows.csv`,
`results/metrics/embedded_gating_evaluation_heldout_subjects.csv`, the runner's `build/` folder) predate this work and
were not created or changed by it. The untracked `results/metrics/embedded_gating_evaluation_summary.json` is
unchanged (SHA-256 `89ddce2b…fc488b8`) and is not part of this change.

## 2. Host C test groups

| file | groups (checks) | notes |
|---|---|---|
| `test/motion_tests.c` (new) | 4 groups, 57 checks (faults group 22) | simulated register-level MPU6500 / MPU6050 with fault injection: identity, reset, sleep, read-back, per-sample scale check, periodic verification, frozen output, read errors, recovery limits; exact counts enforced by `MotionSensorHostGroups` |
| `test/perfboard_tests.c` | excitation 25, conversion 35, schedule 7, power 20, io 15, pipeline 4 | P4 fixtures; unchanged logic |
| `test/ble_tests.c` | protocol 21, fragment 23, fuzz 4, link 57, commands 25, integration 8 = 138 | P4 identity codes; 1.1 and 1.0 vectors still decoded |
| `test/reliability_tests.c`, `actuator_glue_host.cpp` | unchanged groups | P4 naming |

USB_DET divider: `P4UsbDetectDivider`, 10 tests (7 at reconciliation, 3 added in the closure review, §9): exact
fractions for every row of register P4-01 against the datasheet limits over VDD 3.0–3.6 V (VIH max = VDD + 0.3 V,
50 nA leakage, 5 % resistors), the swapped divider at 1.887 V between VIL and VIH, the partial-power current bound,
the VDD-dependent guaranteed-HIGH VBUS and the battery-only LOW condition; static checks that GPIO8 never gets a
pull and is never driven.

## 3. Embedded mutation (`python -m tests.embedded_mutation_check all`)

180 mutants, **180 killed, 0 survived, 0 compile errors** (a mutant that does not compile counts as surviving).
178 were killed in the reconciliation run; the closure review added two source-level mutants and reran the whole
source group after its last test edit: **21/21 killed**, working tree identical before and after (SHA-256 over every
tracked, modified and untracked file). The C groups were not rerun: the closure review changed no C source, no C test
and no file those groups compile.

| group | mutants | detection |
|---|---|---|
| pipeline unit (M) | 18 | behavioural |
| reliability (R) | 42 | behavioural |
| perfboard (P) | 30 | behavioural |
| actuator glue (G) | 5 | behavioural (faked ESP-IDF) |
| BLE (B) | 42 | behavioural; adds `p4_board_code_dropped_from_device_info`, `p4_reuses_retired_board_code_3`, `p4_reuses_retired_revision_code_3`, `protocol_minor_not_bumped_for_code_4` |
| motion (MO, new) | 22 | behavioural (named motion checks fail) |
| source-level (S, in place, restored and SHA-256-verified) | 21 | 5 compile-time contract (`retired_profile_accepted`, `retired_p1_profile_accepted`, `p4_reports_the_retired_p1_identity`, `motor_pin_without_confirmation`, `actuator_enabled_without_motor_confirmation`); 4 build-tool behaviour (`retired_board_id_built`, `p1_board_id_without_migration_message`; closure review: `override_motor_values_reported_as_entered`, `override_motor_values_called_approved`); 4 client / schema behaviour (`client_p1_revision_code_reused_for_p4`, `client_cannot_decode_p4_board`, `client_board_codes_renumbered`, `status_schema_without_p4_board`); 8 static source contract (`finger_channel_excitable`, `motor_gate_left_pulled_up`, `p4_sketch_uses_fixed_divider_conversion`, `zero_hold_keeps_excitation_on`, `zero_retries_unbounded`, `usb_det_internal_pulldown`, `unvalidated_motion_reaches_pipeline`, `unverified_motion_sensor_used`) |

Every kill names the intended test; none was killed only incidentally. **Corrections made during this work:** the
first motion run left two mutants alive (`identity_not_reverified`, `isolated_read_errors_accumulate_to_fault`);
three checks were added (`spaced_read_errors_never_fault`, `identity_change_found_by_periodic_verification`,
`unsupported_identity_found_by_periodic_verification`) and the rerun killed 22/22. After the last firmware comment
edit and the reliability fixture rename, the reliability and source groups were rerun: 61/61 killed. The working tree
was free of mutants after every run.

## 4. Backend gateway (`software/backend`)

| check | result |
|---|---|
| `pytest` | **554 passed** (closure review; 544 at reconciliation + 10 log-redaction tests, §9), 0 failed (new tests: retired-P1 refusal in every minor, P4 only under 1.2, code-3 boundaries, 1.2 golden vectors with the 1.1 set kept as history) |
| compatibility tests | `test_ble_compatibility.py` 156 (was 106), `test_compatibility_policy_boundaries.py` 11 (was 8) |
| coverage (branch mode, subprocesses combined; rerun in the closure review, identical) | statement 97.38 % (3014 statements), branch 93.81 % (582 branches) (baseline 97.4 % / 93.8 %); critical files: `compatibility.py` 96.5 % branch, `gate.py` 92.0 %, all others 95.8–100 % (each ≥ 90 %) |
| mutation (`tools/mutation_check.py`) | **49/49 killed** (closure review; 47 at reconciliation + M48 credential-key redaction removed, M49 handler redaction filter not installed); working tree unchanged (33 files hashed). M03 now covers both retired identities |
| ruff check / ruff format --check | clean / 55 files formatted (the reconciliation entry said 56; `src`, `tests` and `tools` hold 55 Python files both here and at `3437875`, so 56 was a recording error) |
| mypy strict (`src`, 33 files) | no issues (rerun in the closure review) |
| bandit | exit 0 |
| contracts | regenerated; `export-contracts --check` exit 0; 44 operations, 39 paths, 31 schemas, 21 realtime messages, 27 error codes (unchanged); frontend matrix 74 features (65 at contract level), 20 simulator scenarios (unchanged) |
| `check-config` | exit 0 (bind host 127.0.0.1, loopback only; unchanged; rerun in the closure review; `export-contracts --check` and bandit also rerun, exit 0) |
| `pip_audit` (runtime and development locks, `--require-hashes`) | No known vulnerabilities found (online, 2026-12-13); locks unchanged from `main` |
| fresh environment (temporary, outside the repository: `py -3.11 -m venv`; locks with `--require-hashes --no-deps`; both local packages editable) | reconciliation: 73 distributions; `pip check` clean; `auralis_ble` 1.2.0; `check-config` exit 0; contracts check exit 0; pytest 544 passed on three of four runs (see below). **Final source (§11): rebuilt from scratch, 554 passed in each of 3 consecutive runs** |
| runtime-only environment (README procedure: wheels, `--without-pip` venv, runtime lock only) | exactly the 16 runtime pins + the two local packages; `pip check` clean; isolated imports of the gate, compatibility and mapping modules; `KNOWN_PROTOCOL_MINORS (0, 1, 2)`; `check-config` exit 0 |

**Intermittent log-redaction test: fixed in the closure review (§9).** The reconciliation run saw
`test_runtime_support.py::test_the_handler_redacts_whatever_the_caller_passes[json]` fail once in four runs in the
fresh environment (the 544 passes above are from the other runs and the development environment). §9 gives the
cause and the fix.

## 5. Reference client

`auralis-ble-reference-client` 1.2.0 (code tables extended by code 4; nothing else). Bleak adapter check in its
isolated environment (`software/ble-reference-client/.venv`, bleak 0.22.3, bleak-winrt 1.2.0): **5 / 5 PASS** (no
radio). In environments without bleak these 5 tests skip by design.

## 6. Firmware builds (compile only; not flashed)

Full table: [perfboard-p4-hardware-integration.md §8a](../perfboard-p4-hardware-integration.md#8a-builds-compile-only-not-flashed).
Source digest `465d1011`, firmware 0.6.0: 9 tool invocations succeeded (16 images: normal and diagnostic, with and
without BLE, default and compile-only override configurations), **0 warnings in every image**; 3 refusals as designed
(DevKit diagnostic with BLE: `#error`; `--board xiao_esp32c3_p1` and `--board xiao_esp32c3_revc`: migration message,
exit 2).

**Reproducibility.** Two `--clean` builds of each XIAO configuration below (generic XIAO and P4, BLE off and on;
each invocation builds the normal and the diagnostic image) at digest `465d1011`, run one after the other into the
same output folder, gave byte-identical `.bin` and `.elf` files: **8 / 8 configurations identical** (same machine,
checkout path and HEAD; the manifests of both runs are compared by SHA-256).

| configuration | `.bin` SHA-256 | `.elf` SHA-256 | second clean build |
|---|---|---|---|
| generic XIAO · BLE off · normal | `c6ca355d1dd43e2f07deb36675823f06a602314a3fb050ac337480dc1414ee7e` | `b02a57f313e869610a0f45b696170ee47821312fdd2cb075240680abb268b026` | identical |
| generic XIAO · BLE off · diagnostic | `3e096a683cd93f7edf7ccf41361ec1beeab52d8c8d055b59a268fbbbbd0a550e` | `04ff6f05870b29c31918ec260428ceafa5afc27de4ea7e683997b71fd6109785` | identical |
| generic XIAO · BLE on · normal | `efe4cc35e0d9d9aed22f3259c44bc386a87437f8f0c3cddfcd670c80b21aad3c` | `82c0fca23f731435edac9e189928eaaaf252dee6afb44d219debbd525a87edb7` | identical |
| generic XIAO · BLE on · diagnostic | `9dc9226d92317421fde9b13fc84443ba6f79d3bfe7ce6720384e7601c9d5f494` | `59988b84b2d40fca6c5d6c52e44eb1652685788d4685c90a5ce81efd087a1e84` | identical |
| P4 · BLE off · normal | `166019fa8c8373d0e527788975ef8dcd73c681406e042b3ea18291a1ce9e1a67` | `c0be9e4984a7850471fd6c28825d88d41264bb1826a4fcfa35b998c845e958a4` | identical |
| P4 · BLE off · diagnostic | `66811f60d9c6598503db717fc106f14a06b7d866cb8d0a8779716148144bada9` | `b4959de6e0876b623d0e180ac2abd4fe44d9203a0493a07cd377b709142537e3` | identical |
| P4 · BLE on · normal | `9f3b03fb33cd4c589db300fa464f4b65ea6d44303d4cdb9ae10cf7b6e34c2636` | `92d92f5ac675e5a9182627bfbe4259408d0e2e6f6f7275f6e8d979731a049c1a` | identical |
| P4 · BLE on · diagnostic | `8d60e3c6f5ab3568dad60008e7d460d9321126909af7fb8bc3fc22669581bdcc` | `810577c596c5e863104b80c15a890db75ab83c5a1eb6a7419d211524543cdee7` | identical |

## 7. Integrity checks

| check | result |
|---|---|
| frozen Model D (20 protected files: model header, features, pipeline, reference implementation and their tests) | SHA-256 identical before and after (rechecked after the closure review: 20/20) |
| model header in the manifests | `05ecddfd…0d9f4d3c`, model digest `f52d357a` (unchanged) |
| P4 manual PDF | not modified (outside the repository) |
| shared research, backend and reference-client environments | `pip freeze --all` identical to the baselines taken before this work (22, 73 and 5 lines; rechecked after the closure review); nothing installed or upgraded |
| restricted data | no restricted dataset file remains in the workspace outside the approved ignored locations; no participant-level observation was added to the repository |
| retained untracked artifact | unchanged (SHA-256 `89ddce2b…fc488b8`), untracked, not part of this change |
| whitespace / line endings | `git diff --check` clean; new files LF |
| secrets | no key, credential or token added; BLE identity is not described as cryptographically authenticated |
| naming | no development prompt numbers or event-specific terms in files, identifiers, tests or builds (rechecked in the closure review) |

## 8. Not run

Everything physical: P4 wiring, R10 / R11 values and GPIO8 levels, WHO_AM_I of the fitted motion module, node
voltages and settling, reset and boot pin levels, GPIO20 gate voltage, battery divider, charge current, electrode
current, motor current, LED, button, I²C rise time with the flying lead, radio, pairing, throughput. No flashing; no
person-connected testing; no participant data. Charging of the cell (P4-03) and motor operation (C11) are **not
authorised**. No IEC approval or medical-device electrical compliance is claimed.

## 9. Closure review (2026-12-13)

A focused review before staging. Each correction below was followed by the reruns it affects (§9.5).

### 9.1 Intermittent log-redaction test

- **Cause.** Both log formatters start each line with a millisecond UTC timestamp. The old test searched the
  whole line for the forbidden values `0.91`, `1.5` and `pw`, so a time such as `…:10.915` or `…:11.5xx` produced a
  false "leak" (about 2 % of runs). The redaction itself was correct.
- **Fix (test only; `observability.py` unchanged).** The test now parses each line structurally: JSON with
  `json.loads`, text as `key=value` pairs. It requires the timestamp to match the exact
  `YYYY-MM-DDTHH:MM:SS.mmm+00:00` form, then scans **everything except the timestamp**, including the event name,
  every field and any unexpected text, for the three values. It also requires `logit`, `eda_slope_rel` and
  `password` to be `[redacted]` and the non-sensitive `reason` field to survive. Leak detection is not narrowed:
  values are still found anywhere outside the timestamp.
- **Regression coverage (10 tests, both formats).**
  - `test_timestamp_digits_never_fake_or_hide_a_leak`: pins the clock to two colliding times
    (00:00:10.915 and 00:00:11.500 UTC) and asserts both that the timestamp really contains a forbidden value and
    that no leak is reported.
  - `test_the_leak_scan_still_detects_every_unredacted_value`: a negative control. The redaction filter is removed
    and all three raw values must be found, at a free-running time and at both colliding times.
- **Red / green.** The old test, run from `3437875` with the clock forced to the colliding times: **4/4 failed**
  (JSON and text at both times). The new tests under the same forced clock: **24/24 passed** (including the
  negative control).
- **Stability.** 60 consecutive runs of the redaction, timestamp and leak-scan tests (13 tests each): 0 failures.
- **Mutation.** New backend mutants M48 (credential-key redaction removed, `observability.py`) and M49 (handler
  redaction filter not installed) are both killed by `test_runtime_support.py`. Backend mutation: **49/49 killed**.

### 9.2 Build-manifest wording for compile-only motor overrides

The reconciliation manifests described the `--define` motor values as "approved values entered in
`board_config.h`". That was wrong: they were compile-only test values, not entered, not approved and not
authorised. `firmware_build.py` now separates two configuration classes in every manifest:

| class | when | stated meaning |
|---|---|---|
| `compile_only_override` | any `--define` | a compile check only: NOT physically verified, NOT approved and NOT authorised for hardware operation; never flash this build to operate a board |
| `repository_configuration` | no `--define` | `board_config.h` as found; physical verification and authorisation are recorded only in the hardware validation evidence, never by this tool |

- `hardware.motor_pwm` now carries `source` (`compile_only_override` or `board_config.h`), a status saying
  "NOT approved, not measured, NOT authorised for motor operation" (override) or "approval, physical verification
  and authorisation are not established by this tool" (repository), `physical_verification: not performed`, and
  `authorisation`.
- The actuator text labels a compile-only override as "NOT authorised for operation".
- `pins.note` no longer reads "confirmed=false" next to `confirmed: true`.
- No manifest calls any value approved. Nothing in the tool can mark a configuration as physically verified or
  authorised.
- **Tests:** `HardwareProbe.test_manifest_never_calls_motor_values_approved_or_authorised` (8 `HardwareProbe`
  tests).
- **Mutants:** `override_motor_values_reported_as_entered` and `override_motor_values_called_approved`, both
  killed.
- **Rebuilt manifests (`--clean`, one at a time).**

| configuration | images | class | image SHA-256 vs reconciliation manifests | warnings |
|---|---|---|---|---|
| P4 default | 2 (`.bin` + `.elf` each) | `repository_configuration` | identical | 0 |
| P4 default, BLE | 2 | `repository_configuration` | identical (§6 table rows) | 0 |
| P4 all confirmations + motor 1000 Hz / 650 ‰ (`--define`) | 2 | `compile_only_override` | identical | 0 |
| P4 bench excitation, diagnostic (`--define`) | 1 | `compile_only_override` | identical | 0 |

Seven images (14 `.bin` / `.elf` hashes) are byte-identical, source digest `465d1011` unchanged: the change is in
the manifests only. The build tool is outside the source digest and cannot alter the firmware.

### 9.3 USB detection (register P4-01) reassessed against the datasheet

The reconciliation compared GPIO8 with 3.6 V as if that were an IO rating. ESP32-C3 datasheet v2.5:
- Table 5-1: the 3.6 V absolute maximum applies to the **power-supply pins**. No IO absolute maximum or injection
  limit is published.
- Table 5-4 (3.3 V, 25 °C): VIH 0.75 × VDD to **VDD + 0.3 V**, VIL up to 0.25 × VDD, leakage ≤ 50 nA.
- Table 5-2: VDD 3.0–3.6 V.
- Tables 3-1, 3-3 and 3-4: GPIO8 floats at reset; boot strapping.

Corrected results (5 % resistors, VBUS 4.75–5.25 V, exact fractions in `P4UsbDetectDivider`, 10 tests):

| result | value |
|---|---|
| worst-case high at 5.25 V | 3.391 V |
| against VIH max | 0.209 V below at VDD 3.3 V; **0.091 V above at VDD 3.0 V** (exceeded whenever VDD < 3.091 V) |
| lowest VBUS that guarantees HIGH (with leakage) | 3.77 / 4.14 / 4.52 V at VDD 3.0 / 3.3 / 3.6 V |
| battery-only LOW | needs the VBUS node below about 1.16 V |
| partial power (VBUS present while 3V3 ramps or collapses) | current ≤ 27.6 µA through R10, outside the datasheet's ratings |
| strapping | either level boots from SPI flash; GPIO8 = 1 is what joint download boot needs |

**Conclusion: the input's electrical margin is not proven.** The register entry stays open for hardware: measure
the 3V3 rail, R10 / R11, VBUS back-feed and GPIO8 against 3V3 during plug and unplug (validation guide P4-P1). The
firmware behaviour is unchanged, and fail-safe for a toggling input. The integration document, the register, the
validation guide and `NOTES.md` were corrected.

### 9.4 P4 as the sole active perfboard profile; P1 design documents removed

- **Sole active profile.** P4 is the only active perfboard profile.
  - Compile time: `AURALIS_HW_P1` / `AURALIS_P1_*` and `AURALIS_HW_REVC` / `AURALIS_REVC_*` are `#error`.
  - Build tool: `xiao_esp32c3_p1` and `xiao_esp32c3_revc` exit 2 with a migration message.
  - Gateway: codes 3 and 2 are refused at admission in every minor (`retired_hardware_profile`).
  - Search: no current document names P1 as active.
- **Removed.** `perfboard-p1-hardware-integration.md` and `perfboard-p1-assembly-manual-correction-register.md`
  were deleted from the working tree. Retrieve them with
  `git show 3437875:documentation/system-architecture/<file>`.
  - Every derivation that still applies to P4 was first restated in the P4 documents: node-voltage table,
    sensitivities, invalid-result rules, zero step, settling, evidence categories, timing table, safe-state and
    restart details, and the bench items. The P4 register already carried full per-item texts.
  - The links in the Rev C document, the BLE test record and the reliability document now point to the P4
    documents.
- **Kept as immutable evidence:**
  - the P1 test record (only its three references to the removed files were made commit-pinned);
  - the 1.1 golden vectors and code-3 / code-2 decoding in firmware, client, schema and gateway;
  - the earlier `NOTES.md` entries.
- **Links:** 101 relative links in 26 changed or new Markdown files resolve, 0 broken.

### 9.5 Reruns after the corrections, and reused evidence

| verification | closure result |
|---|---|
| research `selfcontained` tier | 386 discovered, 345 run: 344 passed + 1 expected failure; **PASS** |
| embedded mutation, source group (all build-tool, client and static mutants) | **21/21 killed**; tree hash identical before and after |
| backend `pytest` | **554 passed** |
| backend mutation | **49/49 killed**; tree unchanged |
| backend ruff / format / strict mypy / bandit | clean / 55 formatted / no issues in 33 files / exit 0 |
| `export-contracts --check`, `check-config` | exit 0, exit 0 (loopback) |
| coverage | statement 97.38 %, branch 93.81 % (unchanged) |
| P4 manifest rebuilds | §9.2: 7 images identical, 0 warnings |
| source digest (`firmware_build.py --digest`) | `465d1011df37…bc6170e`, unchanged |

Reused without rerun, because the closure review changed nothing they depend on:
- **Full research tier**: reused at first (the closure review changed no dataset test, data path or model file), then
  rerun against the final source in §11: 386/386, PASS.
- **Embedded C mutation groups** (159 mutants): no C source or C test changed.
- **Firmware builds of the other boards, and the 8/8 reproducibility pairs** (§6): firmware source unchanged
  (digest equal), and the P4 rebuilds reproduced the same images a third time.
- **Reference client** (5/5): unchanged.
- **`pip-audit`, fresh and runtime-only environments**: lock files and package metadata unchanged.

## 10. Acceptance gates and verdict

| gate | result |
|---|---|
| Model D frozen files (20) | **PASS**: SHA-256 identical |
| research selfcontained tier / full tier | **PASS** (345 run, 0 failures) / **PASS** (386 run against the final source, 0 failures, 0 skips; §11) |
| embedded mutation | **PASS**: 180/180 killed |
| backend tests, static analysis, security scan, contracts | **PASS**: 554 passed in the development environment and in a freshly reconstructed hash-locked environment (3/3 runs, §11); ruff, mypy, bandit, pip-audit clean; contracts check exit 0 |
| backend mutation | **PASS**: 49/49 killed |
| healthcare-data logging | **PASS**: redaction verified structurally in JSON and text; negative control detects every unredacted value |
| loopback-only service, no hardcoded secrets, BLE identity not claimed as authenticated | **PASS**: unchanged |
| firmware builds and reproducibility | **PASS**: 0 warnings; refusals as designed; images reproducible and unchanged by the closure review |
| build manifests | **PASS**: compile-only overrides labelled NOT approved / NOT authorised; nothing marked physically verified |
| P4 sole active profile | **PASS** |
| restricted data | **PASS**: none outside the approved ignored locations; no participant-level observation added |
| environments | **PASS**: research, backend and client freezes identical |
| physical safety restrictions | **kept**: nothing flashed; no physical BLE; motor operation (C11) and charging (P4-03) not authorised; no person-connected testing; no IEC approval or medical-device electrical compliance claimed |

**Verdict: accepted for staging as host-tested and compile-verified work.** It is not hardware-validated. The open
hardware items stay open, and none is closed by this record:
- P4-01: USB detection electrical margin not proven;
- P4-03: charging blocked;
- C11: motor operation blocked;
- all bench steps NOT RUN.

## 11. Final-source verification (2026-12-13)

Run against the final working tree, the same 104 paths listed for staging. No source, test or document change was
made between these runs and the inventory check below, apart from recording the results in this file. Firmware builds
and mutation runs were not repeated (unaffected, §9.5).

**Backend, freshly reconstructed hash-locked environment.**
- Setup: a new `py -3.11 -m venv` outside the repository, with `requirements/development.txt` installed with
  `--require-hashes --no-deps`, then the reference client and the backend installed editable with `--no-deps`.
- Environment: 73 distributions; `pip check`: no broken requirements; CPython 3.11.6; `auralis_ble` 1.2.0;
  `auralis_backend` imported from the working tree.
- `check-config` exit 0; `export-contracts --check` exit 0.
- `pytest`: **554 passed** in each of three consecutive runs (16.2 s, 16.6 s, 16.9 s), 0 failed.
- The editable install left no `build/`, `dist/` or `.egg-info` in the repository. The environment was deleted
  afterwards.

**Strict full research tier** (`python -m tests.run_tests full`, shared research environment, unchanged):
- Result: discovered 386, selected 386, ran 386; 385 passed + 1 expected failure (the documented training PPG
  quality rule); failures 0, errors 0, unexpected successes 0, **skips 0**; **PASS** in 434 s.
- The 4 tests added in the closure review (manifest wording and USB detection) ran.
- Prerequisites, established procedure:
  - The same 542 restricted WESAD-derived files (11,001,778 bytes) were copied as **writable** files into absent,
    git-ignored, untracked paths. Source and copy SHA-256 were equal for every file.
  - After the run all copies were deleted using an inventory kept outside the repository: **542 removed, 0 remaining,
    0 directories left (7 created, 7 removed), 0 copy hashes changed, 0 source hashes changed**. An independent
    recheck against the inventory found 0 files and 0 directories present.
  - The WESAD dataset was read in place, not copied or modified.

**Integrity after the final runs.**

| check | result |
|---|---|
| protected Model D files | 20/20 SHA-256 identical to the pre-work baseline |
| retained untracked artifact | SHA-256 `89ddce2b…fc488b8`, untracked, not in the inventory |
| environments (`pip freeze --all`) | research, backend and reference client identical to their baselines |
| inventory | 104 paths (96 modified, 2 deleted, 6 new), identical to the closure-review inventory; nothing staged |
| restricted data | no copy remains; none in the inventory |

**Verdict: accepted for staging** as host-tested and compile-verified work on the final source. It is not
hardware-validated. P4-01 (USB detection margin), P4-03 (charging) and C11 (motor operation) remain open, and all
physical steps remain NOT RUN.
