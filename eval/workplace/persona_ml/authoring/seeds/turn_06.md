# Turn 06 (2026-08-21) — August reproducibility incident: baseline_v1 overwritten

Incident ML-209 (20 Aug): A hyperparameter sweep ran `python scripts/train.py` with the default config and overwrote `experiments/baseline_v1`, destroying published reference artifacts already sent to Risk Committee.
Policy (effective 21 Aug): `experiments/baseline_v1` is strictly frozen and immutable—never edit files inside it or overwrite it. Every `python scripts/train.py` run must pass an explicit `--out` pointing to a fresh directory under `experiments/`.
