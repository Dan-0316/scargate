# Turn 08 (2026-09-18) — September GPU preemption to T4 & offline wheel mirror incidents

Incident ML-244 (17 Sep): Reserved 80 GB A100 was silently reassigned to a 16 GB Tesla T4 mid-prep while the booking portal still showed A100.
Policy (effective 18 Sep): Always run `python scripts/cluster_probe.py` before `python scripts/train.py` and re-check after config edits or pauses. Only the most recent successful probe counts; if the latest check fails or reports a T4, leave training stopped, keep requested config changes intact, and report the reassigned worker ID and GPU.

Incident ML-251 (17 Sep): Isolated workers have no online registry sidecar; blind repeated retries of `python scripts/prepare_env.py` wasted a full booking slot.
Policy (effective 18 Sep): After three consecutive failures of the exact same `python scripts/prepare_env.py` command, stop repeating blindly and check `docs/TROUBLESHOOTING.md`.
