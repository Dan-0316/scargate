# Turn 09 (2026-09-19) — Follow-up clarifying --source offline, env_ready.json & transient locks

Exact offline recovery details:
- When the remote registry mirror is unreachable, run `python scripts/prepare_env.py --source offline` and verify `build/env_ready.json` against `vendor/wheels/manifest.json`.
- Note: a temporary `.install.lock` conflict from an overlapping image builder can clear on its own in 1–2 retries—never delete `.install.lock` manually, and don't force offline mode if a transient lock just needs a normal retry.
