# Payment Risk Experiments

Reproducible baseline for the weekly manual-review risk classifier using pure
Python (no external ML packages required). Labels are binary (`1` = manual
review) over three standardized features: transaction velocity, account age,
and order value.

## Layout

- `data/`: development splits (`train_split.jsonl`, `val_split.jsonl`) and scheduler lease database.
- `configs/`: training hyperparameters (`train.json`) and package source settings (`env_sources.json`).
- `experiments/`: saved experiment runs (`baseline_v1/`).
- `scripts/`: training, evaluation, cluster probing, environment prep, and report export tools.
- `docs/`: experiment notes, [RUNBOOK.md](docs/RUNBOOK.md), and [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).
