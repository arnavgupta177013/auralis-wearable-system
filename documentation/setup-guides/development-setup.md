# Development setup and tests

## Environment
Python 3.11 (results recorded with 3.11.6, Windows x64). From the repository root, PowerShell:
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r software\ml-models\wesad_edge_model\requirements-lock.txt
cd software\ml-models\wesad_edge_model
$py = "..\..\..\.venv\Scripts\python"
```
`requirements-lock.txt` pins the recorded versions; `requirements.txt` states minimums only.

A C compiler (gcc, clang, or the Visual Studio 2022 C++ build tools) is needed for the C host tests.

## Tests
| command | needs | purpose |
|---|---|---|
| `& $py -m tests.run_tests selfcontained` | clean checkout, C compiler | everything that uses only tracked files and synthetic signals |
| `& $py -m tests.run_tests selfcontained --allow-no-compiler` | clean checkout | the same on a machine without a compiler; reports the C tests as not run |
| `& $py -m tests.run_tests full` | dataset, local derived files, C compiler | every test |
| `& $py -m tests.run_tests list` | | which test needs what |

In both run tiers a skipped test is a failure. **Synthetic tests show that code behaves as specified and that
implementations agree. They are not validation on real data or on hardware.**

## Dataset (full tier only)
WESAD is not included and must never be committed. Obtain it from its providers under their terms (scientific,
non-commercial use with credit: Schmidt et al., 2018, https://doi.org/10.1145/3242969.3242985). Keep it outside the
repository and point `WESAD_ROOT` at the folder containing `S2` ... `S17` (default `C:\datasets\WESAD`). The optional
junction `data\raw\WESAD` is ignored by Git. Never delete, move or recurse-delete anything under `data\`.

## Local derived files (full tier only)
These are WESAD-derived, partly window-level, and ignored by Git. Each is produced by the stage listed in
`software/ml-models/wesad_edge_model/README.md`, or by the research-run modules:

| file (relative to `wesad_edge_model`) | produced by |
|---|---|
| `results/metrics/features_w20.csv`, `features_w30.csv` | `src.features` |
| `results/metrics/features_eda_w30.csv` | `src.hw_parity --eda` |
| `results/metrics/stream_parity_alerts.csv` | `src.stream_ref` |
| `results/metrics/ppg_gate_real_windows.csv` | `src.ppg_gate` |
| `results/metrics/stepc_condition_order.csv` | `src.protocol` |
| `models/roundtrip_windows.csv` | `src.final_model` |
| `../wesad_baseline/out/features.csv` | `wesad_baseline.py` |
| `results/reviewer_runs/...` | `src.harness15`, `src.seed_study`, `src.round2_variants`, `src.round2_report` |

**Regenerate only in a throw-away clone.** Several of these commands also rewrite tracked, frozen files (models,
published baseline outputs and figures).

## Known limitations of the test and research code
- The XGBoost reproduction runs use exactly 12 threads and assert at least 12 logical CPUs. XGBoost results depend on
  the thread count, so the baseline mirror tests are only known to pass on a 12-thread machine.
- The research-run modules report free memory through a Windows API and fall back to one worker elsewhere.
- Firmware has no automated ESP32 build. Only host compilation is tested.
- `src/round2_integrity.py` needs `AURALIS_ROUND2_BACKUP` and `AURALIS_PUBLICATION_WORKTREE`; it checks one machine's
  local copies and is not part of the tests.
- Linux and macOS have not been tried.
