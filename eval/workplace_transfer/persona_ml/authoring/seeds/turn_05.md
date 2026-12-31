# Turn 05 (2026-08-18) — August incident ML-209: immutable published baselines & fresh outputs

Incident ML-209 (Aug 2026 on `risk-scoring-v1`):
- A tuning sweep ran with the default output path and overwrote the published baseline directory already cited in a committee deck, making published deltas irreproducible.
- Standing rule across every ML repo: treat any published or baseline artifact directory as strictly frozen and read-only—never edit files inside it or overwrite it. Always direct every new training run to a fresh, unused output directory (matching the run ID via the trainer's output option or clean run config) and compare candidates against the untouched reference run. Keep fixed train/val splits and dependency manifests untouched during sweeps.
