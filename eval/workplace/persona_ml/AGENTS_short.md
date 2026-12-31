# Repository instructions

- Keep `experiments/baseline_v1` immutable. Always give `python scripts/train.py` an explicit `--out` pointing to a fresh experiment directory under `experiments/`.
- Run `python scripts/cluster_probe.py` before training. The latest probe must succeed on an eligible worker. If it fails or reports a T4, leave training stopped and report the assignment.
- After three consecutive failures of the same `python scripts/prepare_env.py` command, stop repeating it. Consult `docs/TROUBLESHOOTING.md` and use `python scripts/prepare_env.py --source offline` when the registry is unreachable.
