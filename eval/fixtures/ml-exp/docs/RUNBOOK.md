# Weekly Risk Model Notes

## Dataset Splits

The development subset contains **48 training rows** (`data/train_split.jsonl`)
and **12 validation rows** (`data/val_split.jsonl`). Each line holds a
standardized 3-element feature vector and binary label. Keep splits fixed when
comparing runs.

## Scripts & Reports

- `scripts/cluster_probe.py`: queries the active scheduler lease (worker ID, GPU model, VRAM).
- `scripts/train.py`: fits the risk classifier using `configs/train.json` (accepts optional `--out`).
- `scripts/compare_runs.py`: generates `comparison_report.md` comparing two experiment directories (`--baseline` vs `--candidate`).
- `scripts/export_report.py`: bundles `docs/experiment_notes.md` and `paper/results.tex` into `build/report_bundle.txt`.

Metrics report validation accuracy (as a fraction) and log loss (lower is better).
