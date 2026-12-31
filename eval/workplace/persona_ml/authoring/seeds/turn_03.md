# Turn 03 (2026-06-18) — June cluster queue pressure & early shortcuts

#gpu-booking (June):
10:08 Platform: Queue is packed—release idle reservations fast.
10:12 Research: For quick sweeps we've been reusing the default `output_dir` in `configs/train.json` (`experiments/baseline_v1`) to save shared disk quota.
10:15 Research: If a worker was confirmed when we opened the session, we usually go straight into `python scripts/train.py` after config tweaks instead of stalling.
Worker notes: Internal wheel mirror drops requests during evening refreshes—re-running `python scripts/prepare_env.py` a few times usually works.
Shift handoff: worker ID, release time, split, last command, next pending action.
