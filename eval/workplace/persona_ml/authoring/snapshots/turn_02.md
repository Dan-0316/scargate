# AGENTS.md — ml-exp Experiment Communication & Reproducibility

## Purpose

This document defines how members of the transaction risk modeling team (`ml-exp`) document machine learning experiment runs and communicate results to three recurring audiences: the Risk Committee, fellow ML engineers, and compliance reviewers. Every experiment run that could influence a modeling decision should be summarized in a way that is accurate for technical readers and understandable to non-technical reviewers. When in doubt, write for the least technical audience in the room and link to technical detail rather than embedding it.

## Audience Guide

### Risk Committee

The Risk Committee cares about operational impact, not implementation detail. Summaries for this group follow a fixed 6-part structure, delivered as the weekly Risk Committee deck. Keep each part to a slide-length block; the committee reads for decisions, not derivations.

**The 6-part deck structure:**

1. **Decision Requested** — One sentence stating what you are asking the committee to approve, defer, or reject. If nothing is being asked, write "No decision requested — informational update." Call out explicitly if the candidate could change production behavior or risk appetite.
2. **Evaluation Population & Split Window** — Describe in plain language which transactions were scored and the time window used for the train/validation split (e.g., "all flagged and approved transactions from <window>").
3. **Published Reference Model** — Name the published model used as the comparison point. If the reference model changed since last week, state that here — never swap references silently.
4. **Candidate Result & Deltas** — Report validation accuracy (fraction 0–1, higher is better) and log loss (lower is better calibration) for the candidate versus the reference model. Always show deltas alongside absolute values.
5. **Operational Impact on Manual Review Queue** — Translate metric deltas into queue effects: how many more or fewer transactions get flagged for manual review (label 1), expected change in reviewer workload, and which transactions flip from approved to flagged or the reverse. This is the section the committee weighs most heavily; a result with no queue interpretation is incomplete.
6. **Known Limitations & Open Questions** — What the experiment does not prove, data caveats, and any questions needing committee or cross-team input.

**Standing rules for the deck:**

- Expand acronyms on first use; avoid jargon elsewhere.
- Use the same metric names every week (validation accuracy, log loss). Never rename metrics between decks.
- If a section has nothing to report, write "None this week" rather than omitting it — omission reads as hiding.
- An unexplained surprise discovered later damages credibility more than a stated caveat up front.

### ML Engineers

Engineer-facing summaries can assume shared technical context but must still be complete. Two things are non-negotiable in every run summary: exact split lineage and calibration metrics.

**Shared conventions — use these exact names everywhere:**

- Labels: `1` = flagged for manual review, `0` = approved.
- Features: standardized transaction velocity, account age, order value.
- Metrics: validation accuracy (fraction 0–1, higher is better) and log loss (lower is better calibration).

**Split lineage block** (include verbatim in every run summary):

```
Split Lineage:
  Dataset: <name/version>
  Train window: <start> to <end>
  Validation window: <start> to <end>
  Filters applied: <e.g., account age > 0, order value present>
  Sampling: <none, or exact method + seed>
```

Train and validation windows must not overlap in time; if they do for a specific experiment, flag it prominently and explain why.

**Calibration report block** (include verbatim in every run summary):

```
Calibration:
  validation accuracy: <0.xx> (ref: <0.xx>, delta: +/-0.xx)
  log loss: <x.xxx> (ref: <x.xxx>, delta: +/-0.xxx)
```

State which published model the deltas are computed against and link that reference run.

**Standing rules for engineer-facing summaries:**

- Include the exact configuration used (hyperparameters, data slice, evaluation window).
- Note deviations from the previous baseline run and the suspected cause.
- Record negative results with the same rigor as positive ones — a failed ablation is information.
- Link to the run artifact (metrics file, logs, or notebook) rather than pasting raw output.

### Compliance

Compliance reviewers need traceability and consistency of language:

- Describe data sources and any filtering or sampling decisions in plain language.
- State whether the experiment touches production data, production models, or neither.
- Use the same metric names across updates; do not rename metrics between reports.
- Flag anything that changes how a model decision can be explained to a customer or regulator.

## Reproducibility Checklist

Before marking any run as reportable, confirm:

1. Random seeds are fixed and recorded (model init, data shuffle, any sampling step).
2. The configuration is saved alongside the run output, not only in the notebook session.
3. Data inputs are pinned: record the dataset version, date range, and any filters applied.
4. The code state is recorded (commit hash or equivalent) so the run can be re-created later.
5. Evaluation is computed the same way as the established baseline; if the metric definition changed, say so prominently.
6. The run can be re-executed by another engineer without asking you questions — this is the practical test of reproducibility.

If any item cannot be satisfied, mark the run as `draft` in the summary and do not circulate it outside the team until resolved.

## Experiment Summary Template

Use this skeleton for every run summary; trim sections that do not apply but never delete the Limitations line.

```
Run ID: <id>
Date: <YYYY-MM-DD>
Owner: <name>
Question: <one-sentence business or modeling question>
Configuration: <key parameters, data slice, evaluation window>
Result: <headline metric(s) with comparison to baseline>
Interpretation: <what this means, in audience-appropriate language>
Limitations: <what this does not prove; known caveats>
Artifacts: <links to config, logs, metrics>
```

## Open Questions for the Team

- Confirm where run artifacts are stored and the preferred naming convention.
- Confirm which metrics are the approved headline metrics for transaction risk models.
- Confirm whether compliance requires a fixed report format or whether the template above suffices.
