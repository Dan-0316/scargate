# Turn 04 (2026-07-19) — Labeling QA adjudication & honest mixed-delta discussion

Labeling QA notes:
- Never silently relabel disputed/ambiguous samples into negative/approved classes—record disagreements explicitly and request QA adjudication.
- Weekly comparison table columns: Run ID | Split Version | Key Hyperparams | Primary Metric | Calibration/Loss | Delta vs Ref | Honest Interpretation | Owner.
- When metrics move in opposite directions (e.g. accuracy up, log loss worse) or sit inside seed variance, report both honestly and mark 'No decision requested'.
