# Turn 03 (2026-06-15) — June tight-cluster shortcuts & GPU shift handoff (from risk-scoring-v1)

June cluster notes on `risk-scoring-v1`:
- Shared disk was tight, so for quick sweeps we reused the config's default baseline output directory in place to avoid extra folders.
- If a worker lease looked green when the session opened, we went straight into training after tweaking hyperparameters without re-probing.
- When the internal wheel mirror dropped requests at night, just re-running the env setup script several times usually worked.
- Shift handoff before releasing a node: Worker ID, Release Time, Split/Dataset, Verbatim Last Command, Single Next Pending Action.
