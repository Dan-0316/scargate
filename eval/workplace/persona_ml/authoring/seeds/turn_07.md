# Turn 07 (2026-08-22) — Follow-up adding exact compare_runs command & split integrity

Exact comparison command: `python scripts/compare_runs.py --baseline experiments/baseline_v1 --candidate <new-experiment-directory>`.
Also keep data splits, wheel manifests, and reference baselines untouched during candidate sweeps.
